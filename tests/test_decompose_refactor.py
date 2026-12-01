"""#246 问题分解链路重构全链路测试（ASGI / MCP / 组合根接缝）。

覆盖：
1. ``action="direct"`` 快路径：仅 1 次内核 + ``options.top_k`` + ``sub_results`` 含 1 项 + 三本账 ``r=1 / rr<=1 / llm=1``；
2. ``action="decompose"`` 并行路径：按 ``decompose_per_sub_top_k`` 并行执行 ``N`` 条子查询，
   ``sub_results`` 组内保序，``retrieved_chunks`` 按 ``(section_id, section_part)`` 轮转去重并保留 ``matched_queries``，
   ``metadata.retrieval.rerank`` 与三本账精确对齐；
3. 单条子查询降级准确标记在对应 ``sub_result.degraded_reason`` 并上浮顶层 ``degraded=True``；
4. 并行子查询在共享异步会话下零并发 ``db.execute`` 竞争，且 Embedding/ES 保持并发；
5. ``write_trace=False`` 不写归属索引也不发送观测；默认中性加载 ``kb_context``；
6. MCP ``rag_decompose`` 与 HTTP ``POST /api/v1/rag/decompose`` 返回一致的 ``DecomposeData``。
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp.utilities.lifespan import combine_lifespans

import tests.test_multi_query_union as u
from app.core.auth import DEV_KEY_POLICY, KeyContext
from app.core.config import settings
from app.models.plan import PLAN_PRESETS, PLAN_PRO
from app.models.usage_event import UsageEvent
from app.schemas.rag import DecomposeData, SubQueryResult
from app.services.decompose_gate import decompose_retrieve
from app.services.query.decompose import DecomposePlan
from app.services.retrieval_options import RetrievalOptions
from tests.fake_db import AsyncRecordingSession, AsyncSessionAdapter, EmptySession


class _StubDecomposeLLM:
    def __init__(self, reply: Any) -> None:
        self._reply = reply
        self.prompts: list[str] = []

    async def chat_structured(self, schema: Any, *, system: str, user: str) -> Any:
        assert schema is DecomposePlan
        self.prompts.append(user)
        return self._reply


class _PerQueryVectorStore:
    """按查询文本返回不同切片列表，并记录收到的 ``top_k``。"""

    def __init__(self, rows_by_query: dict[str, list[dict[str, Any]]]) -> None:
        self._rows_by_query = rows_by_query
        self.calls: list[dict[str, Any]] = []

    async def similarity_search_scope(
        self,
        db: Any,
        query_vector: list[float],
        *,
        tenant_id: str,
        kb_ids: list[str],
        top_k: int,
    ) -> list[dict[str, Any]]:
        # query_vector[0] 编码了查询下标
        idx = int(query_vector[0])
        keys = list(self._rows_by_query)
        q = keys[idx]
        self.calls.append({"query": q, "top_k": top_k})
        return [dict(r) for r in self._rows_by_query[q][:top_k]]


class _IndexedEmbedding:
    """把每条查询编码成对应下标的向量，供 ``_PerQueryVectorStore`` 按查询分派结果。"""

    def __init__(self, ordered_queries: list[str], *, delay_s: float = 0.0) -> None:
        self._ordered = ordered_queries
        self._delay_s = delay_s
        self.queries: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def embed_query(self, query: str) -> list[float]:
        self.queries.append(query)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self._delay_s > 0:
                await asyncio.sleep(self._delay_s)
            idx = self._ordered.index(query)
            return [float(idx), 0.0]
        finally:
            self.in_flight -= 1


class _PerQueryKeyword:
    """按查询文本返回关键词结果，可对指定子查询抛错模拟单路降级。"""

    available = True

    def __init__(
        self,
        rows_by_query: dict[str, list[dict[str, Any]]],
        *,
        fail_queries: set[str] | None = None,
    ) -> None:
        self._rows_by_query = rows_by_query
        self._fail_queries = fail_queries or set()
        self.queries: list[str] = []

    async def keyword_search(
        self,
        query: str,
        *,
        tenant_id: str,
        kb_ids: list[str],
        top_k: int,
    ) -> list[dict[str, Any]]:
        self.queries.append(query)
        if query in self._fail_queries:
            raise RuntimeError(f"ES timeout for {query}")
        return [dict(r) for r in self._rows_by_query.get(query, [])[:top_k]]


class _FakeRerankProvider:
    available = True
    provider_name = "qwen3"
    model_name = "qwen3.7-text-rerank"

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def rerank(
        self, *, query: str, chunks: list[dict[str, Any]], top_n: int
    ) -> list[dict[str, Any]]:
        self.calls.append(query)
        ranked: list[dict[str, Any]] = []
        for idx, row in enumerate(chunks[:top_n]):
            item = dict(row)
            score = round(0.95 - idx * 0.05, 4)
            item["score"] = score
            item["rerank_score"] = score
            ranked.append(item)
        return ranked


class _RecordingQuotaBook:
    def __init__(self) -> None:
        self.checked = 0
        self.recorded: list[int] = []

    async def ensure_available(self) -> None:
        self.checked += 1

    async def record_n(self, n: int) -> None:
        self.recorded.append(n)


def _chunk_row(
    cid: str,
    *,
    score: float,
    section_id: str | None = None,
    section_part: int = 0,
) -> dict[str, Any]:
    return {
        "document_id": f"doc-{cid}",
        "chunk_id": cid,
        "kb_id": u.KB_A,
        "title": f"标题-{cid}",
        "content": f"{cid} 正文",
        "score": score,
        "section_id": section_id,
        "section_part": section_part,
    }


def _patch_kernel_factories(
    monkeypatch: pytest.MonkeyPatch,
    *,
    embedding: Any,
    vector: Any,
    keyword: Any,
) -> None:
    rg = importlib.import_module("app.services.research_gate")
    monkeypatch.setattr(rg, "get_embedding_provider", lambda: embedding)
    monkeypatch.setattr(rg, "get_vector_store", lambda: vector)
    monkeypatch.setattr(rg, "get_keyword_search_provider", lambda: keyword)


# ──────────────────────────────────────────────── 1. direct 快路径与三本账


def test_decompose_direct_fast_path_uses_top_k_and_meters_1_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``action="direct"``：1 次内核 + ``options.top_k`` + ``sub_results`` 含 1 项 + 三本账 ``r=1/rr=1/llm=1``。"""

    query = "退款多久到账"
    rows = [_chunk_row(f"c{i}", score=0.9 - i * 0.05) for i in range(6)]
    llm = _StubDecomposeLLM(DecomposePlan(intent="search", action="direct", sub_queries=[]))
    embedding = _IndexedEmbedding([query])
    vector = _PerQueryVectorStore({query: rows})
    keyword = _PerQueryKeyword({query: rows})
    reranker = _FakeRerankProvider()

    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    rerank_mod = importlib.import_module("app.services.retrieval.rerank")
    monkeypatch.setattr(rerank_mod, "_default_rerank_provider", lambda: _async_val(reranker))
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    r_book, rr_book, llm_book = _RecordingQuotaBook(), _RecordingQuotaBook(), _RecordingQuotaBook()
    gate_mod = importlib.import_module("app.services.retrieval_gate")
    monkeypatch.setattr(gate_mod, "retrieval_quota", lambda **_k: r_book)
    monkeypatch.setattr(gate_mod, "rerank_quota", lambda **_k: rr_book)
    monkeypatch.setattr(gate_mod, "llm_quota", lambda **_k: llm_book)

    original = u.IDENTITY._policy  # noqa: SLF001
    u.IDENTITY.use_policy(  # noqa: SLF001
        dataclasses.replace(
            DEV_KEY_POLICY,
            retrieval_top_k=5,
            retrieval_rerank=True,
            include_parent=False,
            decompose_allowed=True,
            decompose_max_sub_queries=4,
            decompose_per_sub_top_k=2,
        )
    )
    try:
        with u._offline_client(monkeypatch, llm=llm, vector=vector, keyword=keyword) as fake:
            resp = fake["client"].post(
                "/api/v1/rag/decompose",
                json={"kb_ids": [u.KB_A], "query": query},
            )
    finally:
        u.IDENTITY.use_policy(original)  # noqa: SLF001

    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0, body
    data = DecomposeData.model_validate(body["data"])

    assert data.action == "direct"
    assert len(data.sub_results) == 1
    assert data.sub_results[0].sub_query == query
    assert data.sub_results[0].degraded_reason is None
    # direct 走 options.top_k=5，而非 decompose_per_sub_top_k=2
    assert len(data.sub_results[0].chunks) == 5
    assert len(data.retrieved_chunks) == 5
    assert [c.chunk_id for c in data.retrieved_chunks] == [
        c.chunk_id for c in data.sub_results[0].chunks
    ]
    assert embedding.queries == [query]
    assert reranker.calls == [query]

    meta = data.metadata
    assert meta["top_k"] == 5
    assert meta["decompose_max_sub_queries"] == 4
    assert meta["decompose_per_sub_top_k"] == 2
    assert meta["retrieval"]["decomposition"] == {"action": "direct", "queries": [query]}
    assert meta["retrieval"]["rerank"] == {
        "applied": True,
        "calls": 1,
        "per_sub_query": True,
    }

    assert r_book.recorded == [1]
    assert rr_book.recorded == [1]
    assert llm_book.recorded == [1]


# ──────────────────────────────────────────────── 2. decompose 并行路径 + section_part 去重 + 三本账


def test_decompose_parallel_path_preserves_sub_results_and_section_part_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``action="decompose"``：N 条子查询按 ``per_sub_top_k`` 并行执行，保留 ``sub_results`` 与跨段不互吞合并列表。"""

    sub_q1 = "方案 A 价格"
    sub_q2 = "方案 B 价格"
    sub_q3 = "方案 C 价格"
    llm = _StubDecomposeLLM(
        DecomposePlan(
            intent="search",
            action="decompose",
            sub_queries=[sub_q1, sub_q2, sub_q3],
        )
    )

    rows_by_query = {
        sub_q1: [
            _chunk_row("a1", score=0.95),
            _chunk_row("shared", score=0.80),
            _chunk_row("a3", score=0.70),
        ],
        sub_q2: [
            _chunk_row("shared", score=0.92),
            _chunk_row("b2", score=0.85),
            _chunk_row("b3", score=0.60),
        ],
        sub_q3: [
            _chunk_row("c_part0", score=0.91),
            _chunk_row("c_part1", score=0.88),
        ],
    }

    embedding = _IndexedEmbedding([sub_q1, sub_q2, sub_q3], delay_s=0.02)
    vector = _PerQueryVectorStore(rows_by_query)
    keyword = _PerQueryKeyword(rows_by_query)
    reranker = _FakeRerankProvider()

    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    rerank_mod = importlib.import_module("app.services.retrieval.rerank")
    monkeypatch.setattr(rerank_mod, "_default_rerank_provider", lambda: _async_val(reranker))
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    # 覆盖 collapse_results 让 c_part0 / c_part1 带相同 section_id 与不同 section_part
    kernel_mod = importlib.import_module("app.services.retrieval.kernel")

    async def _fake_collapse(
        _db: Any,
        *,
        tenant_id: str,
        chunks: list[dict[str, Any]],
        top_k: int,
        fold_to_sections: bool,
        expand_table_rows: bool,
        max_unit_chars: int,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for row in chunks[:top_k]:
            item = dict(row)
            cid = item["chunk_id"]
            if cid == "c_part0":
                item["section_id"] = "sec-long-c"
                item["section_part"] = 0
            elif cid == "c_part1":
                item["section_id"] = "sec-long-c"
                item["section_part"] = 1
            else:
                item["section_id"] = f"sec-{cid}"
                item["section_part"] = 0
            out.append(item)
        return out

    monkeypatch.setattr(kernel_mod, "collapse_results", _fake_collapse)

    r_book, rr_book, llm_book = _RecordingQuotaBook(), _RecordingQuotaBook(), _RecordingQuotaBook()
    gate_mod = importlib.import_module("app.services.retrieval_gate")
    monkeypatch.setattr(gate_mod, "retrieval_quota", lambda **_k: r_book)
    monkeypatch.setattr(gate_mod, "rerank_quota", lambda **_k: rr_book)
    monkeypatch.setattr(gate_mod, "llm_quota", lambda **_k: llm_book)

    original = u.IDENTITY._policy  # noqa: SLF001
    u.IDENTITY.use_policy(  # noqa: SLF001
        dataclasses.replace(
            DEV_KEY_POLICY,
            retrieval_top_k=5,
            retrieval_rerank=True,
            include_parent=True,
            decompose_allowed=True,
            decompose_max_sub_queries=4,
            decompose_per_sub_top_k=2,
        )
    )
    try:
        with u._offline_client(monkeypatch, llm=llm, vector=vector, keyword=keyword) as fake:
            resp = fake["client"].post(
                "/api/v1/rag/decompose",
                json={"kb_ids": [u.KB_A], "query": "对比方案 A、B、C 的价格"},
            )
    finally:
        u.IDENTITY.use_policy(original)  # noqa: SLF001

    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0, body
    data = DecomposeData.model_validate(body["data"])

    assert data.action == "decompose"
    assert [sr.sub_query for sr in data.sub_results] == [sub_q1, sub_q2, sub_q3]
    # 每组严格 <= decompose_per_sub_top_k=2
    assert [len(sr.chunks) for sr in data.sub_results] == [2, 2, 2]
    assert [c.chunk_id for c in data.sub_results[0].chunks] == ["a1", "shared"]
    assert [c.chunk_id for c in data.sub_results[1].chunks] == ["shared", "b2"]
    assert [c.chunk_id for c in data.sub_results[2].chunks] == ["c_part0", "c_part1"]

    # 合并列表：shared 跨 sub_q1/sub_q2 共识度=2 在第 1 轮排首位并保留两条 matched_queries；
    # c_part0 与 c_part1 同 section_id 不同 section_part 均保留！
    merged_ids = [c.chunk_id for c in data.retrieved_chunks]
    assert merged_ids == ["shared", "a1", "c_part0", "b2", "c_part1"]
    by_id = {c.chunk_id: c for c in data.retrieved_chunks}
    assert by_id["shared"].matched_queries == [sub_q2, sub_q1] or set(
        by_id["shared"].matched_queries or []
    ) == {sub_q1, sub_q2}
    assert by_id["c_part0"].section_part == 0
    assert by_id["c_part1"].section_part == 1

    # 并发验证：3 条子查询的 embedding 并发发出
    assert embedding.max_in_flight >= 2

    assert data.metadata["retrieval"]["decomposition"] == {
        "action": "decompose",
        "queries": [sub_q1, sub_q2, sub_q3],
    }
    assert data.metadata["retrieval"]["rerank"] == {
        "applied": True,
        "calls": 3,
        "per_sub_query": True,
    }
    assert r_book.recorded == [3]
    assert rr_book.recorded == [3]
    assert llm_book.recorded == [1]


# ──────────────────────────────────────────────── 3. 单条子查询降级上浮


def test_single_sub_query_degradation_marks_only_that_sub_result_and_bubbles_top_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sub_q1 = "保修期限规定"
    sub_q2 = "退换货流程"
    llm = _StubDecomposeLLM(
        DecomposePlan(intent="search", action="decompose", sub_queries=[sub_q1, sub_q2])
    )
    rows_by_query = {
        sub_q1: [_chunk_row("a1", score=0.9)],
        sub_q2: [_chunk_row("b1", score=0.8)],
    }
    embedding = _IndexedEmbedding([sub_q1, sub_q2])
    vector = _PerQueryVectorStore(rows_by_query)
    keyword = _PerQueryKeyword(rows_by_query, fail_queries={sub_q2})

    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    monkeypatch.setattr(settings, "RERANK_ENABLED", False)

    with u._offline_client(monkeypatch, llm=llm, vector=vector, keyword=keyword) as fake:
        body = (
            fake["client"]
            .post(
                "/api/v1/rag/decompose",
                json={"kb_ids": [u.KB_A], "query": "保修期限和退换货流程"},
            )
            .json()
        )

    assert body["code"] == 0, body
    data = DecomposeData.model_validate(body["data"])
    assert data.sub_results[0].degraded_reason is None
    assert data.sub_results[1].degraded_reason == "keyword search failed"
    assert data.metadata["retrieval"]["degraded"] is True
    assert data.metadata["retrieval"]["degraded_reason"] == "keyword search failed"


# ──────────────────────────────────────────────── 4. 异步会话零并发竞争 + write_trace=False + kb_context


@pytest.mark.asyncio
async def test_parallel_sub_queries_never_overlap_db_execute_and_respect_write_trace_and_kb_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发子查询共用同一个异步会话时，绝不重叠调用 ``db.execute``；同时校验 ``write_trace=False`` 与中性 ``kb_context``。"""

    class _ConcurrencyGuardSession:
        def __init__(self) -> None:
            self.in_execute = False
            self.execute_calls = 0

        async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            if self.in_execute:
                raise RuntimeError("concurrent db.execute detected on shared AsyncSession")
            self.in_execute = True
            self.execute_calls += 1
            try:
                await asyncio.sleep(0.015)

                class _Result:
                    def all(self) -> list[Any]:
                        return []

                    def scalar_one_or_none(self) -> Any:
                        return None

                    def scalar_one(self) -> int:
                        return 0

                return _Result()
            finally:
                self.in_execute = False

    class _FakeKB:
        id = u.KB_A
        name = "售后服务库"
        description = "退换货与质保政策"

    kb_access = importlib.import_module("app.services.decompose_gate")

    async def _visible(_db: Any, *, tenant_id: str, kb_id: str) -> Any:
        return _FakeKB()

    monkeypatch.setattr(kb_access, "ensure_visible", _visible)

    sub_queries = ["子问题一", "子问题二", "子问题三"]
    llm = _StubDecomposeLLM(
        DecomposePlan(intent="search", action="decompose", sub_queries=sub_queries)
    )
    embedding = _IndexedEmbedding(sub_queries, delay_s=0.02)

    class _DbTouchingVectorStore:
        async def similarity_search_scope(
            self,
            db: Any,
            query_vector: list[float],
            *,
            tenant_id: str,
            kb_ids: list[str],
            top_k: int,
        ) -> list[dict[str, Any]]:
            # 模拟 PgVectorStore 的 db.execute 调用
            await db.execute("SELECT chunks")
            idx = int(query_vector[0])
            return [_chunk_row(f"v{idx}", score=0.9)]

    keyword = _PerQueryKeyword(
        {q: [_chunk_row(f"k{i}", score=0.8)] for i, q in enumerate(sub_queries)}
    )
    _patch_kernel_factories(
        monkeypatch,
        embedding=embedding,
        vector=_DbTouchingVectorStore(),
        keyword=keyword,
    )

    emitted_traces: list[dict[str, Any]] = []

    async def _fake_emit(**kwargs: Any) -> None:
        emitted_traces.append(kwargs)

    monkeypatch.setattr(kb_access, "emit_retrieval_trace_off_loop", _fake_emit)

    factory_mod = importlib.import_module("app.db.session_factory")
    recorder = AsyncRecordingSession()
    factory_mod.set_async_session_factory(lambda: recorder)

    guard_db = _ConcurrencyGuardSession()
    options = RetrievalOptions(
        mode="hybrid",
        top_k=5,
        fold_to_sections=True,
        expand_table_rows=False,
        max_unit_chars=1600,
        rerank=False,
        decompose_max_sub_queries=4,
        decompose_per_sub_top_k=3,
    )

    try:
        payload = await decompose_retrieve(
            guard_db,  # type: ignore[arg-type]
            tenant_id="tenant_demo",
            kb_ids=[u.KB_A],
            query="同时查三个子问题",
            options=options,
            llm_factory=lambda: _async_val(llm),
            write_trace=False,
        )
    finally:
        factory_mod.set_async_session_factory(None)

    assert payload["action"] == "decompose"
    assert len(payload["sub_results"]) == 3
    # Embedding 真并发，同时 PG execute 零并发冲突
    assert embedding.max_in_flight >= 2
    assert guard_db.execute_calls >= 3
    # 中性 kb_context 自动从可见知识库元数据加载
    assert "售后服务库（退换货与质保政策）" in llm.prompts[0]
    # write_trace=False：不写 UsageEvent、不发观测 trace
    assert recorder.added_of(UsageEvent) == []
    assert emitted_traces == []


@pytest.mark.asyncio
async def test_locked_async_session_uses_savepoint_to_isolate_db_errors() -> None:
    """支持 savepoint 的事务会话下，单次 SQL 失败仅回滚该 savepoint，不污染后续兄弟子查询。"""

    from contextlib import asynccontextmanager

    from app.services.decompose_gate import _LockedAsyncSession

    class _SavepointSession:
        def __init__(self, *, active_tx: bool = True) -> None:
            self._active_tx = active_tx
            self._in_savepoint = False
            self.aborted = False
            self.savepoints_created = 0
            self.savepoints_rolled_back = 0
            self.savepoints_committed = 0

        def in_transaction(self) -> bool:
            return self._active_tx

        @asynccontextmanager
        async def begin_nested(self):
            self.savepoints_created += 1
            self._in_savepoint = True
            try:
                yield
            except BaseException:
                self.savepoints_rolled_back += 1
                raise
            else:
                self.savepoints_committed += 1
            finally:
                self._in_savepoint = False

        async def execute(self, sql: str) -> str:
            if self.aborted:
                raise RuntimeError("InFailedSQLTransactionError: current transaction is aborted")
            if sql == "BAD SQL":
                if not self._in_savepoint:
                    self.aborted = True
                raise RuntimeError("syntax error at BAD SQL")
            return f"ok:{sql}"

    session = _SavepointSession(active_tx=True)
    locked = _LockedAsyncSession(session, asyncio.Lock())  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="syntax error"):
        await locked.execute("BAD SQL")

    # 失败仅回滚 savepoint，未把外层共享事务打成 aborted，后续调用仍成功
    assert session.aborted is False
    assert session.savepoints_rolled_back == 1
    assert await locked.execute("SELECT 1") == "ok:SELECT 1"
    assert session.savepoints_created == 2
    assert session.savepoints_committed == 1

    # 即使外层尚未显式开启事务，支持 begin_nested() 的会话也会通过 savepoint 隔离错误，
    # 防止首次 SQL 失败把隐式事务打成 aborted 而污染后续兄弟子查询
    no_tx = _SavepointSession(active_tx=False)
    locked_no_tx = _LockedAsyncSession(no_tx, asyncio.Lock())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="syntax error"):
        await locked_no_tx.execute("BAD SQL")
    assert no_tx.aborted is False
    assert no_tx.savepoints_rolled_back == 1
    assert await locked_no_tx.execute("SELECT 2") == "ok:SELECT 2"
    assert no_tx.savepoints_created == 2
    assert no_tx.savepoints_committed == 1

    # 无 begin_nested() 的轻替身会话保持直调兼容
    class _PlainFakeSession:
        async def execute(self, sql: str) -> str:
            return f"plain:{sql}"

    locked_plain = _LockedAsyncSession(_PlainFakeSession(), asyncio.Lock())  # type: ignore[arg-type]
    assert await locked_plain.execute("SELECT 3") == "plain:SELECT 3"


# ──────────────────────────────────────────────── 5. HTTP 与 MCP 返回一致 DecomposeData


def test_mcp_rag_decompose_matches_http_decompose_data_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP ``rag_decompose`` 与 HTTP ``POST /api/v1/rag/decompose`` 返回同形 ``DecomposeData``。"""

    sub_q1 = "退款时限"
    sub_q2 = "所需材料"
    llm = _StubDecomposeLLM(
        DecomposePlan(intent="search", action="decompose", sub_queries=[sub_q1, sub_q2])
    )
    rows_by_query = {
        sub_q1: [_chunk_row("c1", score=0.9)],
        sub_q2: [_chunk_row("c2", score=0.8)],
    }
    embedding = _IndexedEmbedding([sub_q1, sub_q2])
    vector = _PerQueryVectorStore(rows_by_query)
    keyword = _PerQueryKeyword(rows_by_query)

    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    monkeypatch.setattr(settings, "RERANK_ENABLED", False)
    monkeypatch.setattr("app.providers.llm.get_llm_provider", lambda: _async_val(llm))

    from app.api.deps import get_current_key
    from tests import fake_db
    from tests.fake_db import async_visible_kb
    from tests.test_mcp_research import JSONRPC_HEADERS, MCP_PATH, _initialize

    router_mod = importlib.import_module("app.api.router")
    error_handlers = importlib.import_module("app.api.error_handlers")
    mcp_server = importlib.import_module("app.mcp_server")
    kb_repo = importlib.import_module("app.repositories.knowledge_base_repository")
    async_session_mod = importlib.import_module("app.db.async_session")
    factory_mod = importlib.import_module("app.db.session_factory")

    key_ctx = KeyContext(
        tenant_id="tenant_mcp_decompose",
        key_id="key-mcp-decompose",
        policy=dataclasses.replace(
            DEV_KEY_POLICY,
            include_parent=False,
            decompose_allowed=True,
            decompose_max_sub_queries=4,
            decompose_per_sub_top_k=3,
        ),
        plan=PLAN_PRESETS[PLAN_PRO],
    )

    monkeypatch.setattr(kb_repo, "get_by_id_for_tenant", async_visible_kb)

    async def _identity(_req: Any, _db: Any) -> KeyContext:
        return key_ctx

    monkeypatch.setattr(mcp_server, "resolve_identity", _identity)
    trace_session = AsyncRecordingSession()
    factory_mod.set_async_session_factory(lambda: trace_session)

    class _ClosableSession(EmptySession):
        def close(self) -> None:
            pass

    req_session = AsyncSessionAdapter(_ClosableSession())
    mcp_app = mcp_server.create_mcp_http_app(
        get_async_db=lambda: req_session,
        retrieve=lambda *_a, **_k: None,
        list_kbs=lambda *_a, **_k: [],
    )
    app = FastAPI(lifespan=combine_lifespans(mcp_app.lifespan))
    app.include_router(router_mod.api_router)
    error_handlers.install_handlers(app)
    app.mount("/mcp", mcp_app)
    fake_db.override_all_db(app, EmptySession())
    app.dependency_overrides[get_current_key] = lambda: key_ctx
    app.dependency_overrides[async_session_mod.get_async_db] = lambda: req_session

    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            mcp_headers = _initialize(client)
            http_resp = client.post(
                "/api/v1/rag/decompose",
                json={"kb_ids": [u.KB_A], "query": "退款多久到账以及需要哪些材料"},
            ).json()
            assert http_resp["code"] == 0, http_resp
            http_data = http_resp["data"]

            mcp_resp = client.post(
                MCP_PATH,
                json={
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": "rag_decompose",
                        "arguments": {
                            "kb_ids": [u.KB_A],
                            "query": "退款多久到账以及需要哪些材料",
                        },
                    },
                },
                headers={**JSONRPC_HEADERS, **mcp_headers},
            ).json()["result"]
            assert mcp_resp.get("isError") is not True, mcp_resp
            mcp_data = json.loads(mcp_resp["content"][0]["text"])
    finally:
        app.dependency_overrides.clear()
        factory_mod.set_async_session_factory(None)

    assert set(http_data) == {
        "query",
        "kb_ids",
        "action",
        "sub_results",
        "retrieved_chunks",
        "metadata",
    }
    assert set(mcp_data) == set(http_data)
    http_data["metadata"].pop("trace_id")
    mcp_data["metadata"].pop("trace_id")
    assert mcp_data == http_data
    # 两者均可通过 DecomposeData / SubQueryResult 模型校验
    parsed = DecomposeData.model_validate(
        {**mcp_data, "metadata": {**mcp_data["metadata"], "trace_id": "0" * 32}}
    )
    assert isinstance(parsed.sub_results[0], SubQueryResult)


# ──────────────────────────────────────────────── 6. Stage 6 三刀精修（#250）


class _PerQueryScoreReranker:
    """按 (query, chunk_id) 返回指定重排分，并可对指定 query 抛错模拟单路/双路失败。"""

    available = True
    provider_name = "qwen3"
    model_name = "qwen3.7-text-rerank"

    def __init__(
        self,
        scores_by_query: dict[str, dict[str, float]],
        *,
        fail_queries: set[str] | None = None,
    ) -> None:
        self._scores = scores_by_query
        self._fail_queries = fail_queries or set()
        self.calls: list[str] = []

    async def rerank(
        self, *, query: str, chunks: list[dict[str, Any]], top_n: int
    ) -> list[dict[str, Any]]:
        self.calls.append(query)
        if query in self._fail_queries:
            raise RuntimeError(f"rerank failed for {query}")
        score_map = self._scores.get(query, {})
        ranked = []
        for row in chunks:
            item = dict(row)
            s = score_map.get(item["chunk_id"], 0.1)
            item["score"] = s
            item["rerank_score"] = s
            ranked.append(item)
        ranked.sort(key=lambda r: r["rerank_score"], reverse=True)
        return ranked[:top_n]


def test_decompose_direct_with_rewritten_query_runs_dual_recall_and_dual_rerank_and_meters_2_rr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``direct + rewritten_query``：对称下发双句池内 RRF 与双路并行重排 ``max`` 取优，三本账 ``r=1/rr=2/llm=1``。"""

    raw_query = "机子连不上网还闪红灯咋整"
    rewritten_query = "设备网络连接失败红灯闪烁排查"
    llm = _StubDecomposeLLM(
        DecomposePlan(
            intent="search",
            action="direct",
            sub_queries=[],
            rewritten_query=rewritten_query,
        )
    )
    rows_by_query = {
        raw_query: [_chunk_row("raw_guard", score=0.92), _chunk_row("shared_mid", score=0.70)],
        rewritten_query: [_chunk_row("rescued", score=0.95), _chunk_row("shared_mid", score=0.80)],
    }
    embedding = _IndexedEmbedding([raw_query, rewritten_query])
    vector = _PerQueryVectorStore(rows_by_query)
    keyword = _PerQueryKeyword(rows_by_query)
    # 双向保护验证：rewritten 救回 rescued(0.97)，raw 兜底保住 raw_guard(0.91)，均压过 shared_mid(0.60)
    reranker = _PerQueryScoreReranker(
        {
            raw_query: {"raw_guard": 0.91, "shared_mid": 0.60, "rescued": 0.25},
            rewritten_query: {"rescued": 0.97, "shared_mid": 0.58, "raw_guard": 0.20},
        }
    )

    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    rerank_mod = importlib.import_module("app.services.retrieval.rerank")
    monkeypatch.setattr(rerank_mod, "_default_rerank_provider", lambda: _async_val(reranker))
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    r_book, rr_book, llm_book = _RecordingQuotaBook(), _RecordingQuotaBook(), _RecordingQuotaBook()
    gate_mod = importlib.import_module("app.services.retrieval_gate")
    monkeypatch.setattr(gate_mod, "retrieval_quota", lambda **_k: r_book)
    monkeypatch.setattr(gate_mod, "rerank_quota", lambda **_k: rr_book)
    monkeypatch.setattr(gate_mod, "llm_quota", lambda **_k: llm_book)

    original = u.IDENTITY._policy  # noqa: SLF001
    u.IDENTITY.use_policy(  # noqa: SLF001
        dataclasses.replace(
            DEV_KEY_POLICY,
            retrieval_top_k=5,
            retrieval_rerank=True,
            include_parent=False,
            decompose_allowed=True,
            decompose_max_sub_queries=4,
            decompose_per_sub_top_k=2,
        )
    )
    try:
        with u._offline_client(monkeypatch, llm=llm, vector=vector, keyword=keyword) as fake:
            resp = fake["client"].post(
                "/api/v1/rag/decompose",
                json={"kb_ids": [u.KB_A], "query": raw_query},
            )
    finally:
        u.IDENTITY.use_policy(original)  # noqa: SLF001

    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0, body
    data = DecomposeData.model_validate(body["data"])

    assert data.action == "direct"
    assert len(data.sub_results) == 1
    assert data.sub_results[0].sub_query == raw_query
    assert [c.chunk_id for c in data.retrieved_chunks] == ["rescued", "raw_guard", "shared_mid"]
    assert [c.chunk_id for c in data.sub_results[0].chunks] == [
        "rescued",
        "raw_guard",
        "shared_mid",
    ]

    assert embedding.queries == [raw_query, rewritten_query]
    assert keyword.queries == [raw_query, rewritten_query]
    assert reranker.calls == [raw_query, rewritten_query]

    assert data.metadata["retrieval"]["degraded"] is False
    assert data.metadata["retrieval"]["decomposition"] == {
        "action": "direct",
        "queries": [raw_query],
        "rewritten_query": rewritten_query,
    }
    assert data.metadata["retrieval"]["rerank"] == {
        "applied": True,
        "calls": 2,
        "per_sub_query": True,
    }
    assert r_book.recorded == [1]
    assert rr_book.recorded == [2]
    assert llm_book.recorded == [1]


@pytest.mark.parametrize(
    ("fail_queries", "expected_degraded", "expected_reason", "expected_calls", "expected_top1"),
    [
        ({"设备网络连接失败红灯闪烁排查"}, False, None, 1, "c1"),
        ({"机子连不上网还闪红灯咋整"}, False, None, 1, "c2"),
        (
            {"机子连不上网还闪红灯咋整", "设备网络连接失败红灯闪烁排查"},
            True,
            "rerank failed",
            0,
            None,
        ),
    ],
)
def test_decompose_direct_rewritten_query_rerank_partial_survival_and_total_fallback_metering(
    monkeypatch: pytest.MonkeyPatch,
    fail_queries: set[str],
    expected_degraded: bool,
    expected_reason: str | None,
    expected_calls: int,
    expected_top1: str | None,
) -> None:
    """``direct + rewritten_query`` 单路重排存活记 ``rr=1`` 且不降级，双路全挂记 ``rr=0`` 且标 ``rerank failed``。"""

    raw_query = "机子连不上网还闪红灯咋整"
    rewritten_query = "设备网络连接失败红灯闪烁排查"
    llm = _StubDecomposeLLM(
        DecomposePlan(
            intent="search",
            action="direct",
            sub_queries=[],
            rewritten_query=rewritten_query,
        )
    )
    rows_by_query = {
        raw_query: [_chunk_row("c1", score=0.90), _chunk_row("c2", score=0.70)],
        rewritten_query: [_chunk_row("c2", score=0.95), _chunk_row("c1", score=0.80)],
    }
    embedding = _IndexedEmbedding([raw_query, rewritten_query])
    vector = _PerQueryVectorStore(rows_by_query)
    keyword = _PerQueryKeyword(rows_by_query)
    reranker = _PerQueryScoreReranker(
        {
            raw_query: {"c1": 0.92, "c2": 0.60},
            rewritten_query: {"c2": 0.96, "c1": 0.50},
        },
        fail_queries=fail_queries,
    )

    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    rerank_mod = importlib.import_module("app.services.retrieval.rerank")
    monkeypatch.setattr(rerank_mod, "_default_rerank_provider", lambda: _async_val(reranker))
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    r_book, rr_book, llm_book = _RecordingQuotaBook(), _RecordingQuotaBook(), _RecordingQuotaBook()
    gate_mod = importlib.import_module("app.services.retrieval_gate")
    monkeypatch.setattr(gate_mod, "retrieval_quota", lambda **_k: r_book)
    monkeypatch.setattr(gate_mod, "rerank_quota", lambda **_k: rr_book)
    monkeypatch.setattr(gate_mod, "llm_quota", lambda **_k: llm_book)

    original = u.IDENTITY._policy  # noqa: SLF001
    u.IDENTITY.use_policy(  # noqa: SLF001
        dataclasses.replace(
            DEV_KEY_POLICY,
            retrieval_top_k=5,
            retrieval_rerank=True,
            include_parent=False,
            decompose_allowed=True,
        )
    )
    try:
        with u._offline_client(monkeypatch, llm=llm, vector=vector, keyword=keyword) as fake:
            resp = fake["client"].post(
                "/api/v1/rag/decompose",
                json={"kb_ids": [u.KB_A], "query": raw_query},
            )
    finally:
        u.IDENTITY.use_policy(original)  # noqa: SLF001

    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0, body
    data = DecomposeData.model_validate(body["data"])

    assert reranker.calls == [raw_query, rewritten_query]
    if expected_top1 is not None:
        assert data.retrieved_chunks[0].chunk_id == expected_top1
    assert data.metadata["retrieval"]["degraded"] is expected_degraded
    assert data.metadata["retrieval"]["degraded_reason"] == expected_reason
    assert data.metadata["retrieval"]["rerank"] == {
        "applied": expected_calls > 0,
        "calls": expected_calls,
        "per_sub_query": True,
    }
    assert r_book.recorded == [1]
    assert rr_book.recorded == [expected_calls]
    assert llm_book.recorded == [1]


def test_decompose_folded_single_sub_query_runs_direct_with_rewritten_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """规划器返回 ``decompose`` 但仅剩 1 条去噪子查询时，折叠为 ``direct + rewritten_query`` 端到端执行。"""

    raw_query = "不想用了号怎么彻底销掉"
    denoised = "账户注销条件与办理流程"
    llm = _StubDecomposeLLM(
        DecomposePlan(
            intent="search",
            action="decompose",
            sub_queries=[denoised],
            rewritten_query=None,
        )
    )
    rows_by_query = {
        raw_query: [_chunk_row("c1", score=0.70)],
        denoised: [_chunk_row("c2", score=0.95)],
    }
    embedding = _IndexedEmbedding([raw_query, denoised])
    vector = _PerQueryVectorStore(rows_by_query)
    keyword = _PerQueryKeyword(rows_by_query)

    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    monkeypatch.setattr(settings, "RERANK_ENABLED", False)

    with u._offline_client(monkeypatch, llm=llm, vector=vector, keyword=keyword) as fake:
        body = (
            fake["client"]
            .post("/api/v1/rag/decompose", json={"kb_ids": [u.KB_A], "query": raw_query})
            .json()
        )

    assert body["code"] == 0, body
    data = DecomposeData.model_validate(body["data"])
    assert data.action == "direct"
    assert len(data.sub_results) == 1
    assert embedding.queries == [raw_query, denoised]
    assert data.metadata["retrieval"]["decomposition"] == {
        "action": "direct",
        "queries": [raw_query],
        "rewritten_query": denoised,
    }


def test_decompose_parallel_high_confidence_second_sub_query_ranks_first_without_mutating_sub_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """第 2 条子查询高重排分切片在第 1 轮排在低分首子查询之前，且首子查询保底不丢、``sub_results`` 原序不变。"""

    sub_q1 = "主题甲说明"
    sub_q2 = "主题乙核心规则"
    llm = _StubDecomposeLLM(
        DecomposePlan(intent="search", action="decompose", sub_queries=[sub_q1, sub_q2])
    )
    rows_by_query = {
        sub_q1: [_chunk_row("q1_low", score=0.90), _chunk_row("q1_second", score=0.80)],
        sub_q2: [_chunk_row("q2_high", score=0.90), _chunk_row("q2_second", score=0.80)],
    }
    embedding = _IndexedEmbedding([sub_q1, sub_q2])
    vector = _PerQueryVectorStore(rows_by_query)
    keyword = _PerQueryKeyword(rows_by_query)
    reranker = _PerQueryScoreReranker(
        {
            sub_q1: {"q1_low": 0.35, "q1_second": 0.25},
            sub_q2: {"q2_high": 0.96, "q2_second": 0.72},
        }
    )

    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    rerank_mod = importlib.import_module("app.services.retrieval.rerank")
    monkeypatch.setattr(rerank_mod, "_default_rerank_provider", lambda: _async_val(reranker))
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    original = u.IDENTITY._policy  # noqa: SLF001
    u.IDENTITY.use_policy(  # noqa: SLF001
        dataclasses.replace(
            DEV_KEY_POLICY,
            retrieval_top_k=5,
            retrieval_rerank=True,
            include_parent=False,
            decompose_allowed=True,
            decompose_max_sub_queries=4,
            decompose_per_sub_top_k=2,
        )
    )
    try:
        with u._offline_client(monkeypatch, llm=llm, vector=vector, keyword=keyword) as fake:
            body = (
                fake["client"]
                .post(
                    "/api/v1/rag/decompose",
                    json={"kb_ids": [u.KB_A], "query": "主题甲和主题乙分别怎么规定"},
                )
                .json()
            )
    finally:
        u.IDENTITY.use_policy(original)  # noqa: SLF001

    assert body["code"] == 0, body
    data = DecomposeData.model_validate(body["data"])

    # sub_results 组内原序完全不变
    assert [c.chunk_id for c in data.sub_results[0].chunks] == ["q1_low", "q1_second"]
    assert [c.chunk_id for c in data.sub_results[1].chunks] == ["q2_high", "q2_second"]
    # 合并列表第 1 轮高重排分 q2_high 排第 1，q1_low 保底排第 2；第 2 轮 q2_second 排在 q1_second 之前
    assert [c.chunk_id for c in data.retrieved_chunks] == [
        "q2_high",
        "q1_low",
        "q2_second",
        "q1_second",
    ]


@pytest.mark.asyncio
async def test_direct_with_rewritten_query_never_overlaps_db_execute_on_shared_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``direct + rewritten_query`` 并发双句向量召回共用异步会话时，绝不重叠 ``db.execute``。"""

    class _ConcurrencyGuardSession:
        def __init__(self) -> None:
            self.in_execute = False
            self.execute_calls = 0

        async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            if self.in_execute:
                raise RuntimeError("concurrent db.execute detected on shared AsyncSession")
            self.in_execute = True
            self.execute_calls += 1
            try:
                await asyncio.sleep(0.015)

                class _Result:
                    def all(self) -> list[Any]:
                        return []

                    def scalar_one_or_none(self) -> Any:
                        return None

                    def scalar_one(self) -> int:
                        return 0

                return _Result()
            finally:
                self.in_execute = False

    class _FakeKB:
        id = u.KB_A
        name = "技术文档"
        description = "网络排查手册"

    dg = importlib.import_module("app.services.decompose_gate")

    async def _visible(_db: Any, *, tenant_id: str, kb_id: str) -> Any:
        return _FakeKB()

    monkeypatch.setattr(dg, "ensure_visible", _visible)

    raw_query = "连不上网咋整"
    rewritten_query = "网络连接故障排查"
    llm = _StubDecomposeLLM(
        DecomposePlan(intent="search", action="direct", rewritten_query=rewritten_query)
    )
    embedding = _IndexedEmbedding([raw_query, rewritten_query], delay_s=0.015)

    class _DbTouchingVectorStore:
        async def similarity_search_scope(
            self,
            db: Any,
            query_vector: list[float],
            *,
            tenant_id: str,
            kb_ids: list[str],
            top_k: int,
        ) -> list[dict[str, Any]]:
            await db.execute("SELECT chunks")
            idx = int(query_vector[0])
            return [_chunk_row(f"v{idx}", score=0.9)]

    keyword = _PerQueryKeyword(
        {raw_query: [_chunk_row("k0", score=0.8)], rewritten_query: [_chunk_row("k1", score=0.85)]}
    )
    _patch_kernel_factories(
        monkeypatch,
        embedding=embedding,
        vector=_DbTouchingVectorStore(),
        keyword=keyword,
    )

    guard_db = _ConcurrencyGuardSession()
    options = RetrievalOptions(
        mode="hybrid",
        top_k=5,
        fold_to_sections=False,
        expand_table_rows=False,
        max_unit_chars=1600,
        rerank=False,
    )

    payload = await decompose_retrieve(
        guard_db,  # type: ignore[arg-type]
        tenant_id="tenant_demo",
        kb_ids=[u.KB_A],
        query=raw_query,
        options=options,
        llm_factory=lambda: _async_val(llm),
        write_trace=False,
    )

    assert payload["action"] == "direct"
    assert embedding.max_in_flight >= 2
    assert guard_db.execute_calls >= 2
    assert payload["metadata"]["retrieval"]["decomposition"] == {
        "action": "direct",
        "queries": [raw_query],
        "rewritten_query": rewritten_query,
    }


@pytest.mark.asyncio
async def test_decompose_backfills_merged_chunks_to_top_k_while_keeping_sub_results_at_per_sub_top_k(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重叠子查询在 ``per_sub_top_k=3`` 下去重不足 ``top_k=5`` 时，``retrieved_chunks`` 零额外调用回补至 5 条，
    同时 ``sub_results`` 每组仍严格恪守 ``per_sub_top_k=3``。
    """

    sub_q1 = "现行政策退货期限天数"
    sub_q2 = "现行政策拆封折旧费标准"
    llm = _StubDecomposeLLM(
        DecomposePlan(intent="search", action="decompose", sub_queries=[sub_q1, sub_q2])
    )
    shared_top3 = [
        _chunk_row("dup1", score=0.95, section_id="sec-dup1"),
        _chunk_row("dup2", score=0.90, section_id="sec-dup2"),
        _chunk_row("dup3", score=0.85, section_id="sec-dup3"),
    ]
    rows_by_query = {
        sub_q1: [
            *shared_top3,
            _chunk_row("gold_a", score=0.78, section_id="sec-gold-a"),
            _chunk_row("extra_a", score=0.70, section_id="sec-extra-a"),
        ],
        sub_q2: [
            *shared_top3,
            _chunk_row("gold_b", score=0.80, section_id="sec-gold-b"),
            _chunk_row("extra_b", score=0.68, section_id="sec-extra-b"),
        ],
    }

    embedding = _IndexedEmbedding([sub_q1, sub_q2])
    vector = _PerQueryVectorStore(rows_by_query)
    keyword = _PerQueryKeyword(rows_by_query)
    reranker = _FakeRerankProvider()
    _patch_kernel_factories(monkeypatch, embedding=embedding, vector=vector, keyword=keyword)
    rerank_mod = importlib.import_module("app.services.retrieval.rerank")
    monkeypatch.setattr(rerank_mod, "_default_rerank_provider", lambda: _async_val(reranker))
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    async def _fake_ensure_visible(_db: Any, *, tenant_id: str, kb_id: str) -> Any:
        return type("_KB", (), {"id": kb_id, "name": "测试库", "description": "规则库"})()

    gate_mod = importlib.import_module("app.services.decompose_gate")
    monkeypatch.setattr(gate_mod, "ensure_visible", _fake_ensure_visible)

    options = RetrievalOptions(
        mode="hybrid",
        top_k=5,
        fold_to_sections=False,
        expand_table_rows=False,
        max_unit_chars=1600,
        rerank=True,
        decompose_max_sub_queries=4,
        decompose_per_sub_top_k=3,
    )

    payload = await decompose_retrieve(
        AsyncSessionAdapter(EmptySession()),  # type: ignore[arg-type]
        tenant_id="tenant_demo",
        kb_ids=[u.KB_A],
        query="现行政策退货期限及拆封折旧费",
        options=options,
        llm_factory=lambda: _async_val(llm),
        write_trace=False,
    )

    assert payload["action"] == "decompose"
    assert [len(sr["chunks"]) for sr in payload["sub_results"]] == [3, 3]
    merged_ids = [c["chunk_id"] for c in payload["retrieved_chunks"]]
    assert len(merged_ids) == 5
    assert merged_ids[:3] == ["dup1", "dup2", "dup3"]
    assert set(merged_ids[3:]) == {"gold_a", "gold_b"}
    assert len(embedding.queries) == 2
    assert len(reranker.calls) == 2


async def _async_val(value: Any) -> Any:
    return value
