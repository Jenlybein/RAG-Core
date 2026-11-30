"""重排的注入缝与回显：编排入口收一个「重排工厂」可调用对象。

接缝有三层，但**只有一个东西在流动**：``rerank_factory``。它从 ``rag_service.retrieve``
（组合根）一路传到 ``rerank_stage``，缺省仍是 ``app.services.retrieval.rerank.get_rerank_provider``
（既有 monkeypatch 接缝，一行不变）。评测因此可以显式装配旧的大模型重排做对照，而生产
路径一行不用改。

本文件守的契约（票 #116）：

* 注入的工厂**真的**决定了这次用哪个实现（不是「收下参数然后丢掉」）；
* 缺省（不注入）仍走既有工厂出口——既有 monkeypatch 接缝保持不变；
* ``metadata.retrieval.rerank`` 多出 ``provider`` / ``model`` 两个键，且**纯增量**：
  ``applied`` / ``candidates`` / ``returned`` / ``duration_ms`` 一个不少；
* 没跑重排（关闭 / 没装 / 没候选）时这两个键是 ``None``——「没有实现可署名」，而不是
  编一个 ``"noop"`` 让读者以为排过一遍。
"""

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.retrieval.rerank import REASON_RERANK_FAILED, rerank_stage
from app.services.retrieval_options import RetrievalOptions


def _chunk(chunk_id: str) -> dict[str, Any]:
    return {
        "document_id": f"doc-{chunk_id}",
        "chunk_id": chunk_id,
        "kb_id": "kb-a",
        "title": f"title-{chunk_id}",
        "content": f"content-{chunk_id}",
        "vector_score": 0.9,
        "bm25_score": None,
        "vector_rank": 1,
        "bm25_rank": None,
        "rrf_score": 0.03,
        "score": 0.03,
    }


class _StubRerank:
    """替身重排：把候选倒过来，并如实署上自己的身份。"""

    def __init__(self, *, available: bool = True, error: Exception | None = None) -> None:
        self.available = available
        self._error = error
        self.calls = 0

    @property
    def provider_name(self) -> str:
        return "stub"

    @property
    def model_name(self) -> str | None:
        return "stub-model"

    async def rerank(self, *, query: str, chunks: list[dict], top_n: int) -> list[dict]:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return list(reversed(chunks))[:top_n]


def _matching_factory(provider: Any) -> Any:
    """与注入缝**同形**的协程工厂（票 #137：真货要 ``await``，替身不许比它宽容）。"""

    async def _build() -> Any:
        return provider

    return _build


# ───────────────────────────────────────────── 重排阶段：工厂决定实现


def test_rerank_stage_uses_the_injected_factory_and_echoes_its_identity() -> None:
    """注入的工厂被真的调用；回显里署的是**它**的名字与模型。"""

    provider = _StubRerank()

    outcome = asyncio.run(
        rerank_stage(
            query="q",
            chunks=[_chunk("c1"), _chunk("c2")],
            top_n=2,
            enabled=True,
            provider_factory=_matching_factory(provider),
        )
    )

    assert provider.calls == 1
    assert [row["chunk_id"] for row in outcome.chunks] == ["c2", "c1"]
    metadata = outcome.as_metadata()
    assert metadata["applied"] is True
    assert metadata["provider"] == "stub"
    assert metadata["model"] == "stub-model"


def test_a_failed_rerank_still_names_the_provider_it_tried() -> None:
    """失败也署名：降级之后最该能回答的就是「刚才试的是哪种重排」。"""

    outcome = asyncio.run(
        rerank_stage(
            query="q",
            chunks=[_chunk("c1"), _chunk("c2")],
            top_n=1,
            enabled=True,
            provider_factory=_matching_factory(_StubRerank(error=RuntimeError("502"))),
        )
    )

    assert outcome.reason == REASON_RERANK_FAILED
    assert [row["chunk_id"] for row in outcome.chunks] == ["c1"], "失败保留融合顺序且恰好 top_n 条"
    assert outcome.as_metadata()["provider"] == "stub"
    assert outcome.as_metadata()["model"] == "stub-model"


def test_the_two_identity_keys_are_additive_on_every_path() -> None:
    """``provider`` / ``model`` 是纯增量键；没跑重排时是 ``None`` 而不是缺席。"""

    disabled = asyncio.run(
        rerank_stage(
            query="q",
            chunks=[_chunk("c1")],
            top_n=1,
            enabled=False,
            provider_factory=_matching_factory(_StubRerank()),
        )
    )
    empty = asyncio.run(
        rerank_stage(
            query="q",
            chunks=[],
            top_n=1,
            enabled=True,
            provider_factory=_matching_factory(_StubRerank()),
        )
    )
    unavailable = asyncio.run(
        rerank_stage(
            query="q",
            chunks=[_chunk("c1")],
            top_n=1,
            enabled=True,
            provider_factory=_matching_factory(_StubRerank(available=False)),
        )
    )

    for outcome in (disabled, empty, unavailable):
        metadata = outcome.as_metadata()
        assert set(metadata) == {
            "applied",
            "candidates",
            "returned",
            "duration_ms",
            "provider",
            "model",
            "calls",
        }
        assert metadata["provider"] is None
        assert metadata["model"] is None
        assert metadata["calls"] == 0


def test_without_a_factory_the_existing_seam_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """不注入时仍走既有工厂出口——既有 monkeypatch 接缝必须一条都不用改。"""

    rerank_module = importlib.import_module("app.services.retrieval.rerank")
    provider = _StubRerank()
    monkeypatch.setattr(rerank_module, "get_rerank_provider", lambda: provider)

    outcome = asyncio.run(
        rerank_stage(query="q", chunks=[_chunk("c1"), _chunk("c2")], top_n=2, enabled=True)
    )

    assert provider.calls == 1
    assert outcome.as_metadata()["provider"] == "stub"


def test_dual_rerank_never_swallows_cancelled_error() -> None:
    """双路并行重排遇到 ``CancelledError`` 必须直接上抛，绝不吞成业务降级。"""

    class _CancellingRerank(_StubRerank):
        async def rerank(self, *, query: str, chunks: list[dict], top_n: int) -> list[dict]:
            if query == "q2":
                raise asyncio.CancelledError()
            return await super().rerank(query=query, chunks=chunks, top_n=top_n)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            rerank_stage(
                query="q1",
                queries=("q1", "q2"),
                chunks=[_chunk("c1"), _chunk("c2")],
                top_n=2,
                enabled=True,
                provider_factory=_matching_factory(_CancellingRerank()),
            )
        )


# ───────────────────────────────────────────── 编排层：把工厂往下传


def test_the_pipeline_forwards_the_rerank_factory_to_the_stage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``hybrid_retrieve`` 不自己造 Provider：它把工厂原样交给重排阶段。"""

    pipeline = importlib.import_module("app.services.retrieval.pipeline")
    captured: dict[str, Any] = {}

    async def _fake_stage(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return SimpleNamespace(
            chunks=kwargs["chunks"][: kwargs["top_n"]],
            reason=None,
            duration_ms=None,
            as_metadata=lambda: {"applied": False},
        )

    async def _no_keyword(**kwargs: Any) -> list[dict]:
        return []

    async def _no_vector_branch(_db: Any, **kwargs: Any) -> list[dict]:
        return []

    monkeypatch.setattr(pipeline, "rerank_stage", _fake_stage)
    monkeypatch.setattr(pipeline, "_vector_branch", _no_vector_branch)
    monkeypatch.setattr(pipeline, "_keyword_branch", _no_keyword)

    factory = _matching_factory(_StubRerank())

    asyncio.run(
        pipeline.hybrid_retrieve(
            db=None,  # 两路分支都被替身接住，这条用例不需要真会话
            tenant_id="t",
            kb_ids=["kb-a"],
            recall_queries=["q"],
            rerank_query="q",
            top_k=3,
            embedding_factory=lambda: None,
            vector_factory=lambda: None,
            keyword_factory=lambda: None,
            rerank_enabled=True,
            rerank_factory=factory,
        )
    )

    assert captured["provider_factory"] is factory


def test_the_retrieval_entry_forwards_the_rerank_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    """组合根收下 ``rerank_factory`` 后必须真的交给编排层（不是收下就丢）。

    票 #140 起，「编排层」的入口是**检索内核**（``app.services.retrieval.kernel``）：
    组合根把工厂交给内核，内核再交给重排阶段。替换点因此跟着接缝搬到了内核模块的
    命名空间里——断言仍然是同一件事：这个工厂一路往下走，没有被丢掉。
    """

    service = importlib.import_module("app.services.rag_service")
    kernel = importlib.import_module("app.services.retrieval.kernel")
    captured: dict[str, Any] = {}

    async def _fake_hybrid(**kwargs: Any) -> Any:
        captured.update(kwargs)
        # ``graph`` 是 #144 给 ``HybridOutcome`` 加的那一栏（注入事实）：替身要同形，
        # 否则内核读它的时候会把「替身缺一栏」报成 AttributeError。
        return SimpleNamespace(
            chunks=[], degraded=False, degraded_reason=None, rerank=None, graph=None
        )

    def _identity_query(query: str, **_kwargs: Any) -> Any:
        return SimpleNamespace(
            raw_query=query,
            effective_query=query,
            search_query=query,
            recall_queries=(query,),
            rewrite_applied=False,
            duration_ms=0.0,
        )

    monkeypatch.setattr(kernel, "hybrid_retrieve", _fake_hybrid)
    monkeypatch.setattr(service, "direct_query", _identity_query)

    async def _visible(_db: Any, *, tenant_id: str, kb_id: str) -> Any:
        return SimpleNamespace(
            id=kb_id,
            tenant_id=tenant_id,
            settings=None,
            name="kb",
            description=None,
        )

    async def _no_collapse(*args: Any, **kwargs: Any) -> list[dict]:
        return []

    async def _empty(*args: Any, **kwargs: Any) -> str:
        return "no_chunks_matched"

    async def _no_trace(**kwargs: Any) -> None:
        return None

    async def _no_generations(*_args: Any, **_kwargs: Any) -> dict[str, int]:
        # 写账前的两次主键读（每篇的当前代 / 缺代篇数）也走请求会话：本用例的会话是 ``None``，
        # 它们与归属索引写入一起被接住——这里测的是「工厂有没有一路往下走」。
        return {}

    async def _no_missing(*_args: Any, **_kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(service, "ensure_visible", _visible)
    monkeypatch.setattr(kernel, "collapse_results", _no_collapse)
    monkeypatch.setattr(service, "_empty_reason", _empty)
    monkeypatch.setattr(service, "record_retrieval_trace", _no_trace)
    monkeypatch.setattr(service, "delivered_generations", _no_generations)
    monkeypatch.setattr(service, "missing_generation_count", _no_missing)
    monkeypatch.setattr(service, "emit_retrieval_trace_off_loop", _no_trace)

    factory = _matching_factory(_StubRerank())
    asyncio.run(
        service.retrieve(
            None,  # 这条路径不需要真会话：可见性与折叠都被替身接住了
            tenant_id="tenant_demo",
            kb_ids=["kb-a"],
            query="退款怎么走",
            options=RetrievalOptions(
                mode="hybrid",
                top_k=5,
                fold_to_sections=True,
                expand_table_rows=True,
                max_unit_chars=2000,
                rerank=True,
            ),
            rerank_factory=factory,
        )
    )

    assert captured["rerank_factory"] is factory


def test_rerank_stage_strips_whitespace_before_deduplicating_queries() -> None:
    """``queries`` 仅首尾空白不同时（如 ``("q", " q ")``），去重后只触发一次单句重排。"""

    seen_queries: list[str] = []

    class _QueryRecordingRerank(_StubRerank):
        async def rerank(self, *, query: str, chunks: list[dict], top_n: int) -> list[dict]:
            seen_queries.append(query)
            return await super().rerank(query=query, chunks=chunks, top_n=top_n)

    provider = _QueryRecordingRerank()
    outcome = asyncio.run(
        rerank_stage(
            query="q",
            queries=("q", " q ", "   "),
            chunks=[_chunk("c1"), _chunk("c2")],
            top_n=2,
            enabled=True,
            provider_factory=_matching_factory(provider),
        )
    )

    assert seen_queries == ["q"]
    assert provider.calls == 1
    assert outcome.calls == 1


def test_rerank_parallel_passes_independent_chunk_copies_to_each_branch() -> None:
    """并发双路重排各自收到独立的切片 dict 拷贝，单路就地修改不会污染另一路或原池。"""

    observed_contents: dict[str, list[str]] = {}

    class _MutatingRerank(_StubRerank):
        async def rerank(self, *, query: str, chunks: list[dict], top_n: int) -> list[dict]:
            if query == "q1":
                chunks[0]["content"] = "mutated-by-q1"
                chunks[0]["score"] = -999.0
                await asyncio.sleep(0.01)
            else:
                await asyncio.sleep(0.01)
                observed_contents[query] = [c["content"] for c in chunks]
            return [
                {
                    **chunk,
                    "score": 0.9 if query == "q2" else 0.5,
                    "rerank_score": 0.9 if query == "q2" else 0.5,
                }
                for chunk in chunks[:top_n]
            ]

    original_chunks = [_chunk("c1"), _chunk("c2")]
    outcome = asyncio.run(
        rerank_stage(
            query="q1",
            queries=("q1", "q2"),
            chunks=original_chunks,
            top_n=2,
            enabled=True,
            provider_factory=_matching_factory(_MutatingRerank()),
        )
    )

    assert observed_contents["q2"] == ["content-c1", "content-c2"]
    assert original_chunks[0]["content"] == "content-c1"
    assert outcome.chunks[0]["content"] == "content-c1"


def test_rerank_single_failure_reports_zero_effective_calls() -> None:
    """单路重排异常或空返回降级时，有效重排次数 ``calls == 0``。"""

    class _FailingRerank(_StubRerank):
        async def rerank(self, *, query: str, chunks: list[dict], top_n: int) -> list[dict]:
            raise RuntimeError("502 upstream")

    class _EmptyRerank(_StubRerank):
        async def rerank(self, *, query: str, chunks: list[dict], top_n: int) -> list[dict]:
            return []

    failed = asyncio.run(
        rerank_stage(
            query="q",
            chunks=[_chunk("c1")],
            top_n=1,
            enabled=True,
            provider_factory=_matching_factory(_FailingRerank()),
        )
    )
    empty = asyncio.run(
        rerank_stage(
            query="q",
            chunks=[_chunk("c1")],
            top_n=1,
            enabled=True,
            provider_factory=_matching_factory(_EmptyRerank()),
        )
    )

    assert failed.applied is False and failed.calls == 0
    assert empty.applied is False and empty.calls == 0
