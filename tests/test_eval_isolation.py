"""app/eval 评测隔离空间管理的单元测试（受控替身，零 PG / ES 依赖）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from app.eval.isolation import (
    EvalIsolationBackend,
    EvalIsolationScope,
    assert_eval_index,
    build_eval_scope,
    prepare_eval_scope,
)


@dataclass
class _FakeKB:
    id: str
    tenant_id: str
    split_strategy: str
    settings: dict[str, Any]
    name: str = ""
    description: str = ""


@dataclass
class _FakeDoc:
    id: str
    tenant_id: str
    kb_id: str
    title: str
    content: str
    status: str = "queued"


@dataclass
class _FakeIsolationBackend(EvalIsolationBackend):
    """可控的内存隔离空间后端替身，同时预置业务租户数据以验证零污染。"""

    kbs: dict[str, _FakeKB] = field(default_factory=dict)
    docs: dict[str, _FakeDoc] = field(default_factory=dict)
    chunks: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    es_indices: dict[str, list[str]] = field(default_factory=dict)
    indexed_calls: list[tuple[str, str]] = field(default_factory=list)
    deleted_indices: list[str] = field(default_factory=list)

    async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None:
        kb = self.kbs.get(kb_id)
        if kb is None or kb.tenant_id != tenant_id:
            return None
        return {
            "id": kb.id,
            "tenant_id": kb.tenant_id,
            "name": kb.name,
            "description": kb.description,
            "split_strategy": kb.split_strategy,
            "settings": dict(kb.settings),
        }

    async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]:
        chunk_count = len(self.chunks.pop(kb_id, []))
        doc_ids = [
            did for did, d in self.docs.items() if d.tenant_id == tenant_id and d.kb_id == kb_id
        ]
        for did in doc_ids:
            self.docs.pop(did, None)
        kb_deleted = 0
        if kb_id in self.kbs and self.kbs[kb_id].tenant_id == tenant_id:
            self.kbs.pop(kb_id)
            kb_deleted = 1
        return {"chunks": chunk_count, "documents": len(doc_ids), "knowledge_bases": kb_deleted}

    async def ensure_kb(
        self,
        *,
        tenant_id: str,
        kb_id: str,
        name: str,
        description: str,
        split_strategy: str,
        chunk_size: int,
    ) -> None:
        self.kbs[kb_id] = _FakeKB(
            id=kb_id,
            tenant_id=tenant_id,
            name=name,
            description=description,
            split_strategy=split_strategy,
            settings={"chunk_size": chunk_size},
        )

    async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]:
        return {
            d.id
            for d in self.docs.values()
            if d.tenant_id == tenant_id and d.kb_id == kb_id and d.status == "ready"
        }

    async def upsert_queued_document(
        self,
        *,
        tenant_id: str,
        kb_id: str,
        document_id: str,
        title: str,
        content: str,
    ) -> None:
        self.docs[document_id] = _FakeDoc(
            id=document_id,
            tenant_id=tenant_id,
            kb_id=kb_id,
            title=title,
            content=content,
            status="queued",
        )

    async def index_document(
        self, *, tenant_id: str, kb_id: str, document_id: str, index_name: str
    ) -> int:
        doc = self.docs[document_id]
        doc.status = "ready"
        self.chunks.setdefault(kb_id, []).append({"document_id": document_id, "title": doc.title})
        self.es_indices.setdefault(index_name, []).append(document_id)
        self.indexed_calls.append((kb_id, index_name))
        return 1

    async def index_exists(self, index_name: str) -> bool:
        return index_name in self.es_indices

    async def delete_index(self, index_name: str) -> str:
        assert_eval_index(index_name)
        self.deleted_indices.append(index_name)
        if index_name in self.es_indices:
            self.es_indices.pop(index_name)
            return f"deleted({index_name})"
        return "absent"


@pytest.mark.asyncio
async def test_eval_isolation_separates_strategies_reuses_cache_and_protects_business_tenant() -> (
    None
):
    """size 与 structure 隔离空间互不覆盖，支持缓存复用与幂等重建，且不污染业务租户。"""

    backend = _FakeIsolationBackend()
    # 预置业务租户知识库、文档与生产索引
    backend.kbs["biz-kb-1"] = _FakeKB(
        id="biz-kb-1",
        tenant_id="biz-tenant",
        split_strategy="structure",
        settings={"chunk_size": 512},
    )
    backend.docs["biz-doc-1"] = _FakeDoc(
        id="biz-doc-1",
        tenant_id="biz-tenant",
        kb_id="biz-kb-1",
        title="prod",
        content="# 业务文档",
        status="ready",
    )
    backend.chunks["biz-kb-1"] = [{"document_id": "biz-doc-1"}]
    backend.es_indices["rag_chunks"] = ["biz-doc-1"]

    corpus = {"doc_a": "# 标题\n正文A", "doc_b": "# 标题\n正文B"}
    scope_size = build_eval_scope("v1-bench", "size", tenant_id="dev-eval-tenant")
    scope_struct = build_eval_scope("v1-bench", "structure", tenant_id="dev-eval-tenant")

    assert isinstance(scope_size, EvalIsolationScope)
    assert scope_size.index_name == "rag_chunks_eval_v1-bench_size"
    assert scope_struct.index_name == "rag_chunks_eval_v1-bench_structure"
    assert scope_size.kb_id != scope_struct.kb_id
    assert scope_size.tenant_id == "dev-eval-tenant"
    assert scope_size.chunk_size == 512
    assert scope_struct.chunk_size == 512

    # 首次准备 size 与 structure：分别建库建索引
    prep_size_1 = await prepare_eval_scope(backend, scope_size, corpus, rebuild=False)
    prep_struct_1 = await prepare_eval_scope(backend, scope_struct, corpus, rebuild=False)
    assert prep_size_1.reused is False
    assert prep_size_1.indexed_docs == 2
    assert prep_struct_1.reused is False
    assert prep_struct_1.indexed_docs == 2
    assert set(backend.es_indices) == {
        "rag_chunks",
        "rag_chunks_eval_v1-bench_size",
        "rag_chunks_eval_v1-bench_structure",
    }

    # 再次准备 size（rebuild=False）：直接复用缓存，不重跑索引
    calls_before = len(backend.indexed_calls)
    prep_size_2 = await prepare_eval_scope(backend, scope_size, corpus, rebuild=False)
    assert prep_size_2.reused is True
    assert prep_size_2.indexed_docs == 0
    assert len(backend.indexed_calls) == calls_before

    # 显式重建 size（rebuild=True）：只删 size 索引与库，structure 与业务租户完好无损
    prep_size_3 = await prepare_eval_scope(backend, scope_size, corpus, rebuild=True)
    assert prep_size_3.reused is False
    assert prep_size_3.indexed_docs == 2
    assert "rag_chunks_eval_v1-bench_size" in backend.deleted_indices
    assert "rag_chunks_eval_v1-bench_structure" not in backend.deleted_indices
    assert "biz-kb-1" in backend.kbs
    assert "biz-doc-1" in backend.docs
    assert "rag_chunks" in backend.es_indices
    assert len(backend.es_indices["rag_chunks_eval_v1-bench_structure"]) == 2


def test_isolation_guardrails_reject_non_eval_index_and_unknown_strategy() -> None:
    """防手滑守卫：拒绝非 eval 索引名与非法切块策略。"""

    with pytest.raises(ValueError, match="eval"):
        assert_eval_index("rag_chunks")

    with pytest.raises(ValueError, match="切块策略"):
        build_eval_scope("v1", "invalid_strategy")


@pytest.mark.asyncio
async def test_prepare_eval_scope_sets_neutral_domain_kb_name_and_description() -> None:
    """评测隔离知识库应写入真实中性业务域名称与描述，且复用旧缓存索引时同步刷新占位描述。"""

    backend = _FakeIsolationBackend()
    corpus = {"doc_a": "# 标题\n正文A"}
    scope = build_eval_scope("golden-v1", "structure", tenant_id="dev-eval-tenant")

    await prepare_eval_scope(backend, scope, corpus, rebuild=False)
    kb = backend.kbs[scope.kb_id]
    assert kb.name == "企业产品与运维知识库"
    assert kb.description == (
        "涵盖硬件产品型号与规格、售后故障码与退换修政策、计费账务与SLA条款、"
        "部署实施、变更发布与值班排障、安全合规及接口配置说明"
    )
    assert "eval:" not in kb.name
    assert "评测隔离空间" not in kb.description

    # 模拟历史已建好的隔离库仍留着旧占位名称与描述：复用索引时不重切，但刷新名称与描述
    kb.name = "eval:golden-v1:structure"
    kb.description = "评测隔离空间 (golden-v1 / structure)"
    calls_before = len(backend.indexed_calls)

    reused = await prepare_eval_scope(backend, scope, corpus, rebuild=False)
    assert reused.reused is True
    assert reused.indexed_docs == 0
    assert len(backend.indexed_calls) == calls_before
    assert backend.kbs[scope.kb_id].name == "企业产品与运维知识库"
    assert backend.kbs[scope.kb_id].description == (
        "涵盖硬件产品型号与规格、售后故障码与退换修政策、计费账务与SLA条款、"
        "部署实施、变更发布与值班排障、安全合规及接口配置说明"
    )
