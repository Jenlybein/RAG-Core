"""查询优化接入检索编排：两路各拿自己的查询（ASGI 接缝）。

接缝仍是既有的那一个：测试客户端打 ``POST /api/v1/rag/retrieve``，数据库依赖用
``dependency_overrides`` 换掉，Provider 工厂用离线替身换掉（与
``tests/test_hybrid_retrieval.py`` / ``tests/test_hybrid_rerank.py`` 同一套做法，没有
新造接缝）。断言的只有响应体与替身收到的调用，**不发网络、不连 PostgreSQL、不读 .env**。

本文件守的契约（父 spec「查询优化」「降级矩阵」、GLOSSARY「检索链路」）：

* 混合模式：**两路拿同一组句子**（原句 + 改写句，第 15 步起对称）——两个替身各自记账，
  证明它们收到的是同一对句子；
* 单模式也一致：``mode=vector`` 与 ``mode=bm25`` 都逐句搜这一组（否则会出现「开了改写但
  vector 模式只搜一句」这种意外）；
* **重排拿原句**：改写只负责召回，不参与排序判据；
* 改写失败：整单 ``50003``，不是 ``code=0`` 的降级结果；
* **两个开关都关闭**时：两路都拿原句、一次模型都不调、响应与票 4 逐字段一致。

第 15 步删掉了「词表来自知识库 settings」那一节（同义词扩展已下线）：
``kb_settings`` 这个接缝还留着，但库里存着旧的 ``synonyms`` 也不会再被读取。
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.providers.llm.base import LLMProvider
from app.providers.rerank.llm import LLMRerankProvider
from app.services.query.rewrite import QueryRewrite
from tests.fake_db import AsyncSessionAdapter
from tests.retrieval_identity import RetrievalIdentity

RETRIEVE_PATH = "/api/v1/rag/retrieve"
REWRITE_PATH = "/api/v1/rag/rewrite"
TENANT_ID = "tenant_demo"
KB_A = "kb-a"
KB_B = "kb-b"

# 票 #77 起质量参数由密钥配置提供：请求助手把旧写法翻译成「造一个 custom 档的假身份」。
IDENTITY = RetrievalIdentity(TENANT_ID)

REASON_REWRITE_FAILED = "query rewrite failed"


# ─────────────────────────────────────────────────────────────── 替身


class _FakeResult:
    def __init__(self, value: int) -> None:
        self._value = value

    def scalar_one(self) -> int:
        return self._value

    def all(self) -> list[Any]:
        # 拼父块时会查一次同节切片；离线替身没有数据可给，返回空即可。
        return []

    def __iter__(self) -> Any:
        return iter(())


class _FakeDb:
    """只回答「这些库里共有多少条可检索切片」——空结果原因那一次查询要用。"""

    def __init__(self, *, indexed_chunks: int = 1) -> None:
        self.indexed_chunks = indexed_chunks

    def execute(self, _statement: Any) -> _FakeResult:
        return _FakeResult(self.indexed_chunks)

    def close(self) -> None:
        pass


class _RecordingEmbedding:
    """向量一路的入口：``embed_query`` 收到的句子就是向量一路真正用的查询。"""

    def __init__(self) -> None:
        self.queries: list[str] = []

    async def embed_query(self, query: str) -> list[float]:
        self.queries.append(query)
        return [0.1, 0.2, 0.3]


class _FakeVectorStore:
    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = rows or []

    async def similarity_search_scope(self, db, query_vector, *, tenant_id, kb_ids, top_k):
        kb_id = next(iter(kb_ids), None)
        return [{**row, "kb_id": row.get("kb_id", kb_id)} for row in self.rows]

    async def similarity_search(self, db, query_vector, *, tenant_id, kb_id, top_k):
        raise AssertionError("多库检索必须一次范围召回，不许按库循环")


class _RecordingKeyword:
    """关键词一路的入口：``keyword_search`` 收到的句子就是关键词一路真正用的查询。"""

    def __init__(self, rows: list[dict] | None = None) -> None:
        self.rows = rows or []
        self.available = True
        self.queries: list[str] = []

    async def keyword_search(self, query, *, tenant_id, kb_ids, top_k):
        self.queries.append(query)
        return [dict(row) for row in self.rows]


class _SchemaAwareLLM(LLMProvider):
    """一个替身同时服务改写与重排：按 schema 分辨这次是哪一个阶段。

    重排也拿 ``effective_query`` 是本票的契约之一，而它只能从提示词里看出来——所以这里
    把两次调用的 user 提示词都记下来，各自断言。
    """

    def __init__(
        self,
        *,
        rewritten: str | None = None,
        action: str = "expand",
        intent: str = "search",
        reason: str | None = None,
        error: Exception | None = None,
    ) -> None:
        self._rewritten = rewritten
        self._action = action
        self._intent = intent
        self._reason = reason
        self._error = error
        self.rewrite_prompts: list[str] = []
        self.rerank_prompts: list[str] = []
        self.schemas: list[str] = []

    async def chat_structured(self, schema, *, system: str, user: str) -> Any:
        name = getattr(schema, "__name__", str(schema))
        self.schemas.append(name)
        if name == "QueryRewrite":
            self.rewrite_prompts.append(user)
            if self._error is not None:
                raise self._error
            return QueryRewrite(
                intent=self._intent,
                action=self._action,
                query=self._rewritten or "",
                reason=self._reason,
            )
        # 重排：返回有效排序结果，避免空列表被 LLMRerankProvider 判成重排失败而静默降级。
        from app.providers.rerank.llm import RerankRanking, RerankScore

        self.rerank_prompts.append(user)
        return RerankRanking(
            ranking=[
                RerankScore(chunk_id="c1", score=0.9),
                RerankScore(chunk_id="c2", score=0.5),
            ]
        )

    async def chat_json(self, *, system: str, user: str) -> dict:  # pragma: no cover
        raise AssertionError("改写与重排都只走结构化输出")


def _vector_row(chunk_id: str) -> dict:
    return {
        "document_id": f"doc-{chunk_id}",
        "chunk_id": chunk_id,
        "title": f"title-{chunk_id}",
        "content": f"content-{chunk_id}",
        "score": 0.9,
    }


def _keyword_row(chunk_id: str) -> dict:
    return {**_vector_row(chunk_id), "score": 9.0, "kb_id": KB_A}


class _DualStubRerank:
    """支持按查询分路打分/抛错并探测并发度的重排替身。"""

    provider_name = "stub-dual"
    model_name = "stub-dual-v1"

    def __init__(
        self,
        *,
        scores_by_query: dict[str, dict[str, float]] | None = None,
        errors_by_query: dict[str, Exception] | None = None,
        empty_queries: set[str] | None = None,
        available: bool = True,
        concurrent_probe: bool = False,
    ) -> None:
        self.scores_by_query = scores_by_query or {}
        self.errors_by_query = errors_by_query or {}
        self.empty_queries = empty_queries or set()
        self.available = available
        self.concurrent_probe = concurrent_probe
        self.calls: list[dict[str, Any]] = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def rerank(self, *, query: str, chunks: list[dict], top_n: int) -> list[dict]:
        self.calls.append(
            {
                "query": query,
                "chunk_ids": [c["chunk_id"] for c in chunks],
                "top_n": top_n,
            }
        )
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.concurrent_probe:
                await asyncio.sleep(0.01)
            if query in self.errors_by_query:
                raise self.errors_by_query[query]
            if query in self.empty_queries:
                return []
            scores = self.scores_by_query.get(query, {})
            ranked = sorted(
                (
                    {
                        **chunk,
                        "score": scores.get(chunk["chunk_id"], 0.0),
                        "rerank_score": scores.get(chunk["chunk_id"], 0.0),
                    }
                    for chunk in chunks
                ),
                key=lambda item: -item["rerank_score"],
            )
            return ranked[:top_n]
        finally:
            self.in_flight -= 1


@contextmanager
def _offline_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    kb_settings: dict[str, dict] | None = None,
    llm: LLMProvider | None = None,
    keyword: Any = None,
    vector_rows: list[dict] | None = None,
    rerank_provider: Any = None,
) -> Iterator[dict[str, Any]]:
    """离线客户端：``kb_settings`` 是「kb_id → 那一行的 settings（含同义词表）」。"""

    main = importlib.import_module("app.main")
    async_session_mod = importlib.import_module("app.db.async_session")
    service = importlib.import_module("app.services.rag_service")
    kb_repo = importlib.import_module("app.repositories.knowledge_base_repository")

    embedding = _RecordingEmbedding()
    keyword = (
        keyword
        if keyword is not None
        else _RecordingKeyword([_keyword_row("c1"), _keyword_row("c2")])
    )
    v_rows = vector_rows if vector_rows is not None else [_vector_row("c1")]
    monkeypatch.setattr(service, "get_embedding_provider", lambda: embedding)
    monkeypatch.setattr(service, "get_vector_store", lambda: _FakeVectorStore(v_rows))
    monkeypatch.setattr(service, "get_keyword_search_provider", lambda: keyword)

    tables = kb_settings or {}

    async def _kb_for_tenant(_db: Any, kb_id: str, *, tenant_id: str) -> Any:
        rows = tables.get(kb_id)
        return SimpleNamespace(
            id=kb_id,
            tenant_id=tenant_id,
            settings=rows or {},
            name=f"知识库-{kb_id}",
            description="制度与流程",
            # 真行上有的两列（票 #141）：检索范围从库行里读生效版本。
        )

    monkeypatch.setattr(kb_repo, "get_by_id_for_tenant", _kb_for_tenant)

    if llm is not None:
        # 改写与重排都是惰性 import 的，所以替换点仍在「大模型能力出口」上。
        async def _llm_factory(role: str = "fast") -> LLMProvider:
            return llm

        monkeypatch.setattr("app.providers.llm.get_llm_provider", _llm_factory)
        if rerank_provider is None:
            # #116 起生产工厂装的是专用端点，不再返回大模型重排；要测「重排看到哪一句」就得
            # 显式装配旧实现，并且接在**既有**的工厂出口上（同一个替身大模型）。
            rerank_module = importlib.import_module("app.services.retrieval.rerank")
            provider = LLMRerankProvider(
                llm=llm,
                max_candidates=settings.RERANK_MAX_CANDIDATES,
                chunk_max_chars=settings.RERANK_CHUNK_MAX_CHARS,
                timeout_seconds=settings.RERANK_TIMEOUT_SECONDS,
            )
            monkeypatch.setattr(rerank_module, "get_rerank_provider", lambda: provider)

    if rerank_provider is not None:
        rerank_module = importlib.import_module("app.services.retrieval.rerank")
        monkeypatch.setattr(rerank_module, "get_rerank_provider", lambda: rerank_provider)

    from app.api.deps import get_current_key

    main.app.dependency_overrides[async_session_mod.get_async_db] = lambda: AsyncSessionAdapter(
        _FakeDb()
    )
    main.app.dependency_overrides[get_current_key] = IDENTITY.context
    try:
        with TestClient(main.app, raise_server_exceptions=False) as client:
            yield {"client": client, "embedding": embedding, "keyword": keyword}
    finally:
        main.app.dependency_overrides.clear()


def _post(client: TestClient, *, path: str = RETRIEVE_PATH, **body: Any) -> dict:
    payload = {"kb_ids": [KB_A], "query": "退钱怎么弄"}
    # 第 13 步：重排由配置直存参数决定，用 RERANK_ENABLED 同步表达「配置想要重排」。
    rerank = bool(getattr(settings, "RERANK_ENABLED", False))
    payload.update(IDENTITY.apply({"mode": "hybrid", "rerank": rerank, **body}))
    response = client.post(path, json=payload)
    assert response.status_code == 200
    return response.json()


def _retrieval_metadata(body: dict) -> dict:
    return body["data"]["metadata"]["retrieval"]


def _chunk_ids(body: dict) -> list[str]:
    return [chunk["chunk_id"] for chunk in body["data"]["retrieved_chunks"]]


# ─────────────────────────────────────────────── 混合模式：两路各拿自己的


def test_hybrid_mode_feeds_both_channels_the_same_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """**两路拿同一组句子**：向量与关键词都搜「原句 + 改写句」（第 15 步）。

    第 15 步之前这里是「向量两句、关键词第三句（同义词扩展后的改写句）」，
    所以旧断言里那句 ``!=``「两路拿不同的查询是设计」现在正好反过来。
    """

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)

    llm = _SchemaAwareLLM(rewritten="退款的处理流程")

    with _offline_client(monkeypatch, llm=llm) as fake:
        body = _post(fake["client"], path=REWRITE_PATH)

    assert body["code"] == 0
    # 改写开启是「原句 + 改写句都搜」而不是替换；顺序固定为 raw → rewritten。
    assert fake["embedding"].queries == ["退钱怎么弄", "退款的处理流程"]
    assert fake["keyword"].queries == ["退钱怎么弄", "退款的处理流程"], "关键词一路也搜这两句"
    assert fake["embedding"].queries == fake["keyword"].queries, "两路对用句的看法必须一致"
    assert _retrieval_metadata(body)["degraded"] is False
    # 响应里的 query 仍是**原话**：调用方看到的是自己问的那句。
    assert body["data"]["query"] == "退钱怎么弄"
    # 实际检索用句也留档——没有它，「这题为什么变差」无法归因。
    optimization = _retrieval_metadata(body)["query_optimization"]
    assert optimization["rewrite_applied"] is True
    assert optimization["action"] == "expand"
    assert optimization["effective_query"] == "退款的处理流程"
    assert optimization["recall_queries"] == ["退钱怎么弄", "退款的处理流程"]
    assert optimization["rerank_queries"] == ["退钱怎么弄", "退款的处理流程"]


def test_denoise_isolates_poisoned_raw_query_from_recall_and_rerank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`action="denoise"` 彻底隔离含否定/噪音的有毒原句，仅以去噪改写句执行两路召回与单次重排。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    raw_q = "不要看旧版休假制度，也不是病假规定，查一下新版年假结转天数上限"
    denoised_q = "新版年假结转天数上限规则"
    llm = _SchemaAwareLLM(action="denoise", rewritten=denoised_q)
    # 若有毒原句渗入双路重排，c_distractor 会拿到 0.99 压过正确答案 c_target(0.92)。
    rerank = _DualStubRerank(
        scores_by_query={
            raw_q: {"c_distractor": 0.99, "c_target": 0.05},
            denoised_q: {"c_target": 0.92, "c_distractor": 0.12},
        }
    )
    keyword = _RecordingKeyword([_keyword_row("c_distractor"), _keyword_row("c_target")])

    with _offline_client(
        monkeypatch,
        llm=llm,
        keyword=keyword,
        vector_rows=[_vector_row("c_distractor"), _vector_row("c_target")],
        rerank_provider=rerank,
    ) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, query=raw_q, top_k=2, include_parent=False)

    assert body["code"] == 0
    # 顶层仍回显调用方原始提问
    assert body["data"]["query"] == raw_q
    # 两路召回均只收去噪句，绝不向向量或关键词传入有毒原句
    assert fake["embedding"].queries == [denoised_q]
    assert fake["keyword"].queries == [denoised_q]
    # 重排仅用去噪句跑单次，彻底避免有毒原句把干扰文档顶进第 1 名
    assert [call["query"] for call in rerank.calls] == [denoised_q]
    chunks = body["data"]["retrieved_chunks"]
    assert [c["chunk_id"] for c in chunks] == ["c_target", "c_distractor"]
    assert [c["score"] for c in chunks] == [pytest.approx(0.92), pytest.approx(0.12)]

    meta = _retrieval_metadata(body)
    assert meta["degraded"] is False
    assert meta["rerank"]["applied"] is True
    assert meta["rerank"]["calls"] == 1
    assert meta["query_optimization"] == {
        "rewrite_applied": True,
        "action": "denoise",
        "effective_query": denoised_q,
        "recall_queries": [denoised_q],
        "rerank_queries": [denoised_q],
    }


@pytest.mark.parametrize("mode", ["vector", "bm25"])
def test_denoise_single_modes_use_denoised_query_only(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    """单模式（vector / bm25）在 `denoise` 下同样仅发送去噪改写句，不发送有毒原句。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)

    raw_q = "别看旧流程，只查新报销审批节点"
    denoised_q = "新版报销审批节点"
    llm = _SchemaAwareLLM(action="denoise", rewritten=denoised_q)

    with _offline_client(monkeypatch, llm=llm) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, query=raw_q, mode=mode)

    assert body["code"] == 0
    if mode == "vector":
        assert fake["embedding"].queries == [denoised_q]
        assert fake["keyword"].queries == []
    else:
        assert fake["keyword"].queries == [denoised_q]
        assert fake["embedding"].queries == []
    assert _retrieval_metadata(body)["query_optimization"]["action"] == "denoise"


@pytest.mark.asyncio
async def test_retrieve_rewrite_denoise_passes_denoised_primary_rerank_query_to_kernel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`retrieve(..., query_variant="rewrite")` 在 `denoise` 动作下传给内核的 `rerank_query` 也是去噪句。"""

    from app.services.retrieval.kernel import KernelOutcome
    from app.services.retrieval_options import RetrievalOptions

    service = importlib.import_module("app.services.rag_service")
    kb_repo = importlib.import_module("app.repositories.knowledge_base_repository")

    raw_q = "不要看旧版规则，只查新版年假结转上限"
    denoised_q = "新版年假结转上限"
    llm = _SchemaAwareLLM(action="denoise", rewritten=denoised_q)

    async def _llm_factory(_role: str = "default") -> LLMProvider:
        return llm

    async def _kb_for_tenant(_db: Any, kb_id: str, *, tenant_id: str) -> Any:
        return SimpleNamespace(
            id=kb_id, tenant_id=tenant_id, settings={}, name="制度库", description=""
        )

    captured: dict[str, Any] = {}

    async def _fake_kernel(_db: Any, **kwargs: Any) -> KernelOutcome:
        captured.update(kwargs)
        return KernelOutcome(chunks=[], degraded_reason=None, rerank={"applied": True, "calls": 1})

    monkeypatch.setattr("app.providers.llm.get_llm_provider", _llm_factory)
    monkeypatch.setattr(kb_repo, "get_by_id_for_tenant", _kb_for_tenant)
    monkeypatch.setattr(service, "retrieve_kernel", _fake_kernel)

    resp = await service.retrieve(
        AsyncSessionAdapter(_FakeDb()),
        tenant_id=TENANT_ID,
        kb_ids=[KB_A],
        query=raw_q,
        options=RetrievalOptions(
            mode="hybrid",
            top_k=5,
            fold_to_sections=False,
            expand_table_rows=False,
            max_unit_chars=2000,
            rerank=True,
        ),
        query_variant="rewrite",
        write_trace=False,
    )

    assert captured["recall_queries"] == (denoised_q,)
    assert captured["rerank_queries"] == (denoised_q,)
    assert captured["rerank_query"] == denoised_q
    assert resp["metadata"]["retrieval"]["query_optimization"] == {
        "rewrite_applied": True,
        "action": "denoise",
        "effective_query": denoised_q,
        "recall_queries": [denoised_q],
        "rerank_queries": [denoised_q],
    }


@pytest.mark.parametrize(
    ("action", "rewritten"),
    [
        ("keep", "退钱怎么弄"),
        ("keep", ""),
        ("rewrite", "退钱怎么弄"),
    ],
    ids=["explicit_keep", "keep_with_empty_query", "identical_rewrite_normalized"],
)
def test_keep_fastpath_sends_single_raw_query_to_recall_and_rerank(
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    rewritten: str,
) -> None:
    """`keep` 快路径（含改写与原句完全一致）：两路召回与重排均只收到原句一句（#239）。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    llm = _SchemaAwareLLM(action=action, rewritten=rewritten)

    with _offline_client(monkeypatch, llm=llm) as fake:
        body = _post(fake["client"], path=REWRITE_PATH)

    assert body["code"] == 0
    assert fake["embedding"].queries == ["退钱怎么弄"]
    assert fake["keyword"].queries == ["退钱怎么弄"]
    assert len(llm.rerank_prompts) == 1
    assert "退钱怎么弄" in llm.rerank_prompts[0]
    assert _retrieval_metadata(body)["rerank"]["calls"] == 1
    optimization = _retrieval_metadata(body)["query_optimization"]
    assert optimization == {
        "rewrite_applied": True,
        "action": "keep",
        "effective_query": "退钱怎么弄",
        "recall_queries": ["退钱怎么弄"],
        "rerank_queries": ["退钱怎么弄"],
    }


def test_no_content_intent_on_rewrite_endpoint_returns_20033_and_touches_no_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`/rag/rewrite` 判出 `no_content` 时以 20033 提前拦截，零下游召回与重排。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    llm = _SchemaAwareLLM(intent="no_content", action="keep", rewritten="", reason="纯感叹无意图")

    with _offline_client(monkeypatch, llm=llm) as fake:
        body = _post(fake["client"], path=REWRITE_PATH)

    assert body["code"] == 20033
    assert body["data"] is None
    assert fake["embedding"].queries == []
    assert fake["keyword"].queries == []
    assert llm.rerank_prompts == []


def test_rewrite_runs_dual_parallel_rerank_and_rescues_noisy_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`action="rewrite"` 并发对完整融合池执行双路重排，按 `max(score_raw, score_rewritten)` 融合。

    验证方向一（改写救回噪音原句）：原句把目标切片 c3 打低分，改写句给 c3 打最高分；
    融合后 c3 升至第 1，且保留全部五个分列字段，`rerank.calls == 2`。
    """

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    raw_q = "退钱怎么弄"
    rewritten_q = "退款的处理流程"
    llm = _SchemaAwareLLM(rewritten=rewritten_q)
    rerank = _DualStubRerank(
        scores_by_query={
            raw_q: {"c1": 0.60, "c2": 0.50, "c3": 0.10},
            rewritten_q: {"c3": 0.95, "c1": 0.20, "c2": 0.15},
        },
        concurrent_probe=True,
    )
    keyword = _RecordingKeyword([_keyword_row("c1"), _keyword_row("c2"), _keyword_row("c3")])

    with _offline_client(
        monkeypatch,
        llm=llm,
        keyword=keyword,
        vector_rows=[_vector_row("c1"), _vector_row("c2")],
        rerank_provider=rerank,
    ) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, top_k=2, include_parent=False)

    assert body["code"] == 0
    assert rerank.max_in_flight == 2, "原句与改写句两路重排必须并发执行"
    assert [call["query"] for call in rerank.calls] == [raw_q, rewritten_q]
    assert all(call["top_n"] == 3 for call in rerank.calls), "每路必须对完整融合池打分后再融合"

    chunks = body["data"]["retrieved_chunks"]
    assert [c["chunk_id"] for c in chunks] == ["c3", "c1"]
    assert [c["score"] for c in chunks] == [pytest.approx(0.95), pytest.approx(0.60)]
    assert [c["rerank_score"] for c in chunks] == [pytest.approx(0.95), pytest.approx(0.60)]
    # 五个分列字段完整保留：c3 只由关键词命中，c1 两路双命中。
    assert chunks[0]["vector_rank"] is None and chunks[0]["bm25_rank"] == 3
    assert chunks[0]["rrf_score"] == pytest.approx(1 / 63)
    assert chunks[1]["vector_rank"] == 1 and chunks[1]["bm25_rank"] == 1
    assert chunks[1]["rrf_score"] == pytest.approx(2 / 61)

    meta = _retrieval_metadata(body)
    assert meta["degraded"] is False
    assert meta["rerank"]["applied"] is True
    assert meta["rerank"]["calls"] == 2
    assert meta["rerank"]["returned"] == 2


def test_dual_rerank_raw_branch_rescues_broken_chinese_entity_rewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证方向二（原句兜底改坏的中文实体）：改写丢掉专有实体时，原句高分保住正确第 1 名。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    raw_q = "玄武网关限流阈值是多少"
    rewritten_q = "网关限流配置参数"
    llm = _SchemaAwareLLM(rewritten=rewritten_q)
    rerank = _DualStubRerank(
        scores_by_query={
            raw_q: {"c1": 0.92, "c2": 0.40, "c3": 0.10},
            rewritten_q: {"c2": 0.80, "c3": 0.50, "c1": 0.10},
        }
    )
    keyword = _RecordingKeyword([_keyword_row("c1"), _keyword_row("c2"), _keyword_row("c3")])

    with _offline_client(
        monkeypatch,
        llm=llm,
        keyword=keyword,
        vector_rows=[_vector_row("c1"), _vector_row("c2"), _vector_row("c3")],
        rerank_provider=rerank,
    ) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, query=raw_q, top_k=2, include_parent=False)

    chunks = body["data"]["retrieved_chunks"]
    assert [c["chunk_id"] for c in chunks] == ["c1", "c2"]
    assert [c["score"] for c in chunks] == [pytest.approx(0.92), pytest.approx(0.80)]
    assert _retrieval_metadata(body)["rerank"]["calls"] == 2


def test_dual_rerank_tie_breaker_prefers_raw_score_then_original_fused_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同分兜底序：`(-max_score, -raw_branch_score, original_fused_index)` 确定性可复现。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    raw_q = "退钱怎么弄"
    rewritten_q = "退款的处理流程"
    llm = _SchemaAwareLLM(rewritten=rewritten_q)
    # 融合池顺序：c1(idx=0), c2(idx=1), c3(idx=2)；三者 max_score 均为 0.80。
    # c1 原句分 0.80 > c2/c3 的 0.50；c2 与 c3 原句分相同，按融合原序 c2 在 c3 前。
    rerank = _DualStubRerank(
        scores_by_query={
            raw_q: {"c1": 0.80, "c2": 0.50, "c3": 0.50},
            rewritten_q: {"c1": 0.30, "c2": 0.80, "c3": 0.80},
        }
    )
    keyword = _RecordingKeyword([_keyword_row("c1"), _keyword_row("c2"), _keyword_row("c3")])

    with _offline_client(
        monkeypatch,
        llm=llm,
        keyword=keyword,
        vector_rows=[_vector_row("c1"), _vector_row("c2"), _vector_row("c3")],
        rerank_provider=rerank,
    ) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, top_k=3, include_parent=False)

    assert _chunk_ids(body) == ["c1", "c2", "c3"]


def test_retrieve_endpoint_keeps_single_rerank_call_and_zero_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`/rag/retrieve` 开启重排时 `calls == 1`，关闭重排时 `calls == 0`。"""

    rerank = _DualStubRerank(scores_by_query={"退钱怎么弄": {"c1": 0.8, "c2": 0.6}})

    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")
    with _offline_client(monkeypatch, rerank_provider=rerank) as fake:
        body_on = _post(fake["client"], path=RETRIEVE_PATH, include_parent=False)

    assert len(rerank.calls) == 1
    assert _retrieval_metadata(body_on)["rerank"]["calls"] == 1

    monkeypatch.setattr(settings, "RERANK_ENABLED", False)
    with _offline_client(monkeypatch, rerank_provider=rerank) as fake:
        body_off = _post(fake["client"], path=RETRIEVE_PATH, include_parent=False)

    assert _retrieval_metadata(body_off)["rerank"]["calls"] == 0


@pytest.mark.parametrize(
    ("failing_side", "failure_kind"),
    [
        ("raw", "error"),
        ("rewritten", "error"),
        ("raw", "empty"),
        ("rewritten", "empty"),
    ],
)
def test_dual_rerank_single_branch_failure_uses_surviving_branch_without_degrading(
    monkeypatch: pytest.MonkeyPatch,
    failing_side: str,
    failure_kind: str,
) -> None:
    """双路重排单路失败（异常或空返回）：存活路照常生效且不标记整单降级，日志不泄露问句原文。"""

    from structlog.testing import capture_logs

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    raw_q = "RAW-SECRET-QUERY-9a1b"
    rewritten_q = "REWRITTEN-SECRET-QUERY-7c2d"
    failing_q = raw_q if failing_side == "raw" else rewritten_q
    surviving_q = rewritten_q if failing_side == "raw" else raw_q

    llm = _SchemaAwareLLM(rewritten=rewritten_q)
    rerank = _DualStubRerank(
        scores_by_query={surviving_q: {"c3": 0.91, "c2": 0.72, "c1": 0.15}},
        errors_by_query={failing_q: RuntimeError("502 upstream")}
        if failure_kind == "error"
        else {},
        empty_queries={failing_q} if failure_kind == "empty" else set(),
    )
    keyword = _RecordingKeyword([_keyword_row("c1"), _keyword_row("c2"), _keyword_row("c3")])

    with capture_logs() as logs:
        with _offline_client(
            monkeypatch,
            llm=llm,
            keyword=keyword,
            vector_rows=[_vector_row("c1"), _vector_row("c2")],
            rerank_provider=rerank,
        ) as fake:
            body = _post(
                fake["client"], path=REWRITE_PATH, query=raw_q, top_k=2, include_parent=False
            )

    assert body["code"] == 0
    assert _chunk_ids(body) == ["c3", "c2"], "存活路排序截断至 top_k"
    meta = _retrieval_metadata(body)
    assert meta["degraded"] is False
    assert meta["degraded_reason"] is None
    assert meta["rerank"]["applied"] is True
    assert meta["rerank"]["calls"] == 1
    assert meta["rerank"]["returned"] == 2
    log_dump = str(logs)
    assert raw_q not in log_dump and rewritten_q not in log_dump, "告警日志绝不泄露原句或改写句"


@pytest.mark.parametrize(
    "mode",
    ["both_error", "both_empty", "mixed_error_and_empty"],
)
def test_dual_rerank_all_branches_fail_falls_back_to_fusion_order(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    """双路重排全部失败或空返回：回退融合顺序并标记 `rerank failed`，有效 `calls == 0`。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    raw_q = "退钱怎么弄"
    rewritten_q = "退款的处理流程"
    llm = _SchemaAwareLLM(rewritten=rewritten_q)

    errors: dict[str, Exception] = {}
    empty: set[str] = set()
    if mode == "both_error":
        errors = {raw_q: RuntimeError("timeout"), rewritten_q: RuntimeError("502")}
    elif mode == "both_empty":
        empty = {raw_q, rewritten_q}
    else:
        errors = {raw_q: RuntimeError("timeout")}
        empty = {rewritten_q}

    rerank = _DualStubRerank(errors_by_query=errors, empty_queries=empty)
    keyword = _RecordingKeyword([_keyword_row("c1"), _keyword_row("c2"), _keyword_row("c3")])

    with _offline_client(
        monkeypatch,
        llm=llm,
        keyword=keyword,
        vector_rows=[_vector_row("c1"), _vector_row("c2")],
        rerank_provider=rerank,
    ) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, top_k=2, include_parent=False)

    assert body["code"] == 0
    assert _chunk_ids(body) == ["c1", "c2"], "融合顺序截断至 top_k"
    meta = _retrieval_metadata(body)
    assert meta["degraded"] is True
    assert meta["degraded_reason"] == "rerank failed"
    assert meta["rerank"]["applied"] is False
    assert meta["rerank"]["returned"] == 0
    assert meta["rerank"]["calls"] == 0


def test_rewrite_skips_dual_rerank_when_rerank_quota_is_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重排额度耗尽时 `/rag/rewrite` 跳过双路重排：`calls == 0` 且报 `rerank quota exhausted`。"""

    from app.services import rerank_gate

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    class _ExhaustedLedger:
        async def has_capacity(self) -> bool:
            return False

    monkeypatch.setattr(rerank_gate, "rerank_quota", lambda **_kwargs: _ExhaustedLedger())

    llm = _SchemaAwareLLM(rewritten="退款的处理流程")
    rerank = _DualStubRerank(scores_by_query={"退钱怎么弄": {"c2": 0.9}})

    with _offline_client(monkeypatch, llm=llm, rerank_provider=rerank) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, include_parent=False)

    assert body["code"] == 0
    assert rerank.calls == [], "重排额度耗尽时一次重排端点都不许调"
    meta = _retrieval_metadata(body)
    assert meta["degraded"] is True
    assert meta["degraded_reason"] == "rerank quota exhausted"
    assert meta["rerank"]["applied"] is False
    assert meta["rerank"]["calls"] == 0


# ─────────────────────────────── 三本账与归属索引：rerank 按真实次数记账


class _MemoryQuotaStore:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def incrby(self, key: str, amount: int) -> int:
        self.values[key] = self.values.get(key, 0) + amount
        return self.values[key]

    async def get(self, key: str) -> str | None:
        val = self.values.get(key)
        return None if val is None else str(val)

    async def expire(self, key: str, ttl: int) -> None:
        pass


@pytest.mark.parametrize(
    ("path", "action", "rewritten", "rerank_on", "fail_mode", "expected_rr"),
    [
        (RETRIEVE_PATH, "keep", "退钱怎么弄", True, "none", 1),
        (REWRITE_PATH, "keep", "退钱怎么弄", True, "none", 1),
        (REWRITE_PATH, "denoise", "退款的处理流程", True, "none", 1),
        (REWRITE_PATH, "expand", "退款的处理流程", True, "none", 2),
        (REWRITE_PATH, "expand", "退款的处理流程", True, "single", 1),
        (REWRITE_PATH, "expand", "退款的处理流程", False, "none", 0),
        (REWRITE_PATH, "expand", "退款的处理流程", True, "all", 0),
    ],
    ids=[
        "retrieve_single_rerank_1",
        "rewrite_keep_single_rerank_1",
        "rewrite_denoise_single_rerank_1",
        "rewrite_expand_dual_rerank_2",
        "rewrite_expand_dual_rerank_single_branch_failed_1",
        "rewrite_rerank_disabled_0",
        "rewrite_expand_dual_rerank_all_failed_0",
    ],
)
def test_rerank_quota_and_usage_event_meter_rr_match_actual_calls(
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    action: str,
    rewritten: str,
    rerank_on: bool,
    fail_mode: str,
    expected_rr: int,
) -> None:
    """门禁层 `rerank` 计量账与归属索引 `usage_events.meter_rr` 必须按真实重排次数如实记账。"""

    from datetime import datetime, timezone

    from app.models.usage_event import UsageEvent
    from app.services import quota_gate, rerank_gate, retrieval_gate
    from tests.fake_db import AsyncRecordingSession

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    monkeypatch.setattr(settings, "RERANK_ENABLED", rerank_on)
    monkeypatch.setattr(settings, "RERANK_BASE_URL", "https://rerank.example/v1")
    monkeypatch.setattr(settings, "RERANK_API_KEY", "test-rerank-key")

    store = _MemoryQuotaStore()
    moment = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    counters = quota_gate.QuotaCounters(
        store, clock=lambda: moment, namespace=quota_gate.RERANK_NAMESPACE
    )

    def _fake_rerank_quota(**kwargs: Any) -> quota_gate.QuotaLedger:
        return quota_gate.QuotaLedger(
            tenant_id=kwargs["tenant_id"],
            key_id=kwargs["key_id"],
            window=counters.window(),
            limits=quota_gate.QuotaLimits(
                key_qps=10,
                tenant_qps=10,
                key_daily=100,
                tenant_daily=100,
                namespace=quota_gate.RERANK_NAMESPACE,
                label="rerank ",
            ),
            counters=counters,
            enabled=True,
        )

    monkeypatch.setattr(retrieval_gate, "rerank_quota", _fake_rerank_quota)
    monkeypatch.setattr(rerank_gate, "rerank_quota", _fake_rerank_quota)

    factory_mod = importlib.import_module("app.db.session_factory")
    trace_session = AsyncRecordingSession()
    factory_mod.set_async_session_factory(lambda: trace_session)

    raw_q = "退钱怎么弄"
    llm = _SchemaAwareLLM(action=action, rewritten=rewritten)
    errors_by_query: dict[str, Exception] = {}
    if fail_mode == "all":
        errors_by_query = {raw_q: RuntimeError("502"), rewritten: RuntimeError("502")}
    elif fail_mode == "single":
        errors_by_query = {rewritten: RuntimeError("502")}

    rerank = _DualStubRerank(
        scores_by_query={
            raw_q: {"c1": 0.7, "c2": 0.4},
            rewritten: {"c2": 0.9, "c1": 0.3},
        },
        errors_by_query=errors_by_query,
    )

    try:
        with _offline_client(monkeypatch, llm=llm, rerank_provider=rerank) as fake:
            body = _post(fake["client"], path=path, include_parent=False)
    finally:
        factory_mod.set_async_session_factory(None)

    assert body["code"] == 0

    usage_rows = trace_session.added_of(UsageEvent)
    assert len(usage_rows) == 1
    assert usage_rows[0].meter_rr == expected_rr

    if expected_rr == 0:
        assert store.values == {}
    else:
        assert len(store.values) == 4, "Key 级与租户级的 QPS / 日额四格均应同步记账"
        assert all(value == expected_rr for value in store.values.values())
        assert all(key.startswith(quota_gate.RERANK_NAMESPACE) for key in store.values)


# ─────────────────────────────────── 第 13 步：改写模型失败即整单 50003


def test_a_failed_rewrite_is_a_50003_and_touches_no_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`/rag/rewrite` 模型失败 → 50003，不降级、不返回切片、不烧一次召回。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)
    llm = _SchemaAwareLLM(error=TimeoutError("模型超时"))

    with _offline_client(
        monkeypatch,
        llm=llm,
    ) as fake:
        body = _post(fake["client"], path=REWRITE_PATH)

    assert body["code"] == 50003, "模型失败不再包成 code 0 的降级结果"
    assert body["data"] is None
    assert fake["embedding"].queries == [], "被拒的请求不该白烧一次嵌入"


def test_a_failed_rewrite_happens_before_any_channel_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型失败发生在召回之前：后面的通道故障根本没有机会发生。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)

    class _BrokenKeyword(_RecordingKeyword):
        async def keyword_search(self, query, *, tenant_id, kb_ids, top_k):
            raise RuntimeError("connection refused: elasticsearch")

    llm = _SchemaAwareLLM(error=RuntimeError("模型服务 502"))

    with _offline_client(monkeypatch, llm=llm, keyword=_BrokenKeyword()) as fake:
        body = _post(fake["client"], path=REWRITE_PATH)

    assert body["code"] == 50003
    assert body["data"] is None


# ─────────────────────────────────────────────── 单模式：各自生效


def test_vector_mode_searches_both_sentences(monkeypatch: pytest.MonkeyPatch) -> None:
    """``mode=vector`` 同样逐句搜这两句：单模式不是「只搜改写句」的例外。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)

    llm = _SchemaAwareLLM(rewritten="退款的处理流程")

    with _offline_client(monkeypatch, llm=llm) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, mode="vector")

    assert body["code"] == 0
    # #31：单模式同样吃并集，顺序固定；改写句仍在其中（effective_query 语义保留）。
    assert fake["embedding"].queries == ["退钱怎么弄", "退款的处理流程"]
    assert fake["keyword"].queries == [], "单模式不碰另一路"


def test_bm25_mode_searches_both_sentences(monkeypatch: pytest.MonkeyPatch) -> None:
    """``mode=bm25`` 逐句搜这两句：字面那一路的并集在单模式下也要成立。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", True)

    llm = _SchemaAwareLLM(rewritten="退款的处理流程")

    with _offline_client(monkeypatch, llm=llm) as fake:
        body = _post(fake["client"], path=REWRITE_PATH, mode="bm25")

    assert body["code"] == 0
    assert fake["keyword"].queries == ["退钱怎么弄", "退款的处理流程"]
    assert fake["embedding"].queries == [], "单模式不碰另一路"


# ─────────────────────────────────────────── 两个开关都关闭：与票 4 一致


def test_both_switches_off_keeps_the_raw_query_on_both_channels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归红线：两路都拿原句、一次模型都不调、``degraded=false``。"""

    monkeypatch.setattr(settings, "QUERY_REWRITE_ENABLED", False)

    async def _forbidden(_role: str = "fast") -> LLMProvider:  # pragma: no cover
        raise AssertionError("两个开关都关时不许装配大模型")

    monkeypatch.setattr("app.providers.llm.get_llm_provider", _forbidden)

    # 库里就算还留着旧的 synonyms 配置也不该扩展：这一路已经不存在了。
    with _offline_client(monkeypatch) as fake:
        body = _post(fake["client"])

    assert fake["embedding"].queries == ["退钱怎么弄"]
    assert fake["keyword"].queries == ["退钱怎么弄"]
    metadata = _retrieval_metadata(body)
    assert metadata["degraded"] is False
    assert metadata["degraded_reason"] is None
