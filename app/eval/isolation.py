"""评测隔离空间管理：按「评测集 × 切块策略」隔离知识库与关键词索引（ADR-0037）。"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Protocol

from app.core.config import settings
from app.eval.registry import (
    DEFAULT_EVAL_KB_DESCRIPTION,
    DEFAULT_EVAL_KB_NAME,
    resolve_kb_profile,
)
from app.models.knowledge_base import (
    DEFAULT_CHUNK_SIZE,
    SPLIT_STRATEGIES,
    resolve_formats,
)

_SAFE_TOKEN_RE = re.compile(r"[^a-z0-9_-]+")

#: 评测隔离知识库默认采用真实中性的业务域名称与描述，贴近生产租户用法，不泄露具体题目或答案。
EVAL_KB_NAME = DEFAULT_EVAL_KB_NAME
EVAL_KB_DESCRIPTION = DEFAULT_EVAL_KB_DESCRIPTION


def _sanitize_slug(raw: str, *, fallback: str = "default") -> str:
    cleaned = _SAFE_TOKEN_RE.sub("-", raw.strip().lower()).strip("-_")
    return cleaned or fallback


def assert_eval_index(index_name: str) -> None:
    """防手滑守卫：只允许操作名称中包含 ``eval`` 的评测索引，绝不碰生产索引。"""
    if "eval" not in index_name:
        raise ValueError(f"拒绝操作非评测索引 {index_name!r}：评测隔离空间索引名必须包含 'eval'。")


def eval_index_name(dataset_id: str, split_strategy: str, *, base_index: str = "rag_chunks") -> str:
    """生成形如 ``rag_chunks_eval_<dataset>_<strategy>`` 的物理索引名。"""
    if split_strategy not in SPLIT_STRATEGIES:
        raise ValueError(f"不支持的切块策略: {split_strategy!r}")
    base = _sanitize_slug(base_index, fallback="rag_chunks").replace("-", "_")
    if not base.endswith("_eval"):
        base = f"{base}_eval"
    ds_slug = _sanitize_slug(dataset_id)
    return f"{base}_{ds_slug}_{split_strategy}"


def eval_kb_id(dataset_id: str, split_strategy: str) -> str:
    """生成长度不超过 36 字符的确定性隔离知识库 ID。"""
    if split_strategy not in SPLIT_STRATEGIES:
        raise ValueError(f"不支持的切块策略: {split_strategy!r}")
    ds_slug = _sanitize_slug(dataset_id)
    candidate = f"eval-{ds_slug}-{split_strategy}"
    if len(candidate) <= 36:
        return candidate
    digest = hashlib.sha256(f"{dataset_id}:{split_strategy}".encode("utf-8")).hexdigest()[:8]
    prefix = ds_slug[: 36 - len(f"eval--{split_strategy[:4]}-{digest}")]
    return f"eval-{prefix}-{split_strategy[:4]}-{digest}"


def eval_document_id(dataset_id: str, split_strategy: str, doc_stem: str) -> str:
    """生成长度不超过 36 字符的确定性隔离文档 ID（不同策略互不碰撞）。"""
    digest = hashlib.sha256(
        f"{dataset_id}\0{split_strategy}\0{doc_stem}".encode("utf-8")
    ).hexdigest()[:24]
    return f"evaldoc-{digest}"


@dataclass(frozen=True, slots=True)
class EvalIsolationScope:
    """单个「评测集 × 切块策略」的隔离空间描述。"""

    dataset_id: str
    split_strategy: str
    tenant_id: str
    kb_id: str
    index_name: str
    chunk_size: int


@dataclass(frozen=True, slots=True)
class PreparedEvalScope:
    """隔离空间准备结果：指明是否命中缓存复用，以及本次重建/写入的统计。"""

    scope: EvalIsolationScope
    reused: bool
    indexed_docs: int
    deleted_counts: dict[str, int]
    doc_id_to_stem: dict[str, str]


def build_eval_scope(
    dataset_id: str,
    split_strategy: str,
    *,
    tenant_id: str | None = None,
    chunk_size: int | None = None,
    base_index: str = "rag_chunks",
) -> EvalIsolationScope:
    """构造评测隔离空间描述符。"""
    if split_strategy not in SPLIT_STRATEGIES:
        raise ValueError(f"不支持的切块策略: {split_strategy!r}")
    resolved_tenant = tenant_id if tenant_id is not None else settings.DEV_TENANT_ID
    resolved_chunk_size = chunk_size if chunk_size is not None else DEFAULT_CHUNK_SIZE
    index_name = eval_index_name(dataset_id, split_strategy, base_index=base_index)
    assert_eval_index(index_name)
    return EvalIsolationScope(
        dataset_id=dataset_id,
        split_strategy=split_strategy,
        tenant_id=resolved_tenant,
        kb_id=eval_kb_id(dataset_id, split_strategy),
        index_name=index_name,
        chunk_size=resolved_chunk_size,
    )


_EVAL_INDEX_PIN_COUNT: int = 0
_EVAL_INDEX_BASE: str | None = None


@contextmanager
def pinned_eval_index(index_name: str) -> Iterator[None]:
    """在上下文内将 ``settings.ELASTICSEARCH_INDEX`` 钉死到评测隔离索引并支持并发重入安全恢复。"""
    global _EVAL_INDEX_PIN_COUNT, _EVAL_INDEX_BASE
    assert_eval_index(index_name)
    if _EVAL_INDEX_PIN_COUNT == 0:
        _EVAL_INDEX_BASE = settings.ELASTICSEARCH_INDEX
    previous = settings.ELASTICSEARCH_INDEX
    _EVAL_INDEX_PIN_COUNT += 1
    settings.ELASTICSEARCH_INDEX = index_name
    try:
        yield
    finally:
        _EVAL_INDEX_PIN_COUNT = max(0, _EVAL_INDEX_PIN_COUNT - 1)
        if _EVAL_INDEX_PIN_COUNT == 0:
            settings.ELASTICSEARCH_INDEX = (
                _EVAL_INDEX_BASE if _EVAL_INDEX_BASE is not None else previous
            )
            _EVAL_INDEX_BASE = None


class EvalIsolationBackend(Protocol):
    """隔离空间存储与索引后端协议（便于单测注入可控替身）。"""

    async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None: ...

    async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]: ...

    async def ensure_kb(
        self,
        *,
        tenant_id: str,
        kb_id: str,
        name: str,
        description: str,
        split_strategy: str,
        chunk_size: int,
    ) -> None: ...

    async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]: ...

    async def upsert_queued_document(
        self,
        *,
        tenant_id: str,
        kb_id: str,
        document_id: str,
        title: str,
        content: str,
    ) -> None: ...

    async def index_document(
        self,
        *,
        tenant_id: str,
        kb_id: str,
        document_id: str,
        index_name: str,
    ) -> int: ...

    async def index_exists(self, index_name: str) -> bool: ...

    async def delete_index(self, index_name: str) -> str: ...


class PostgresElasticsearchIsolationBackend:
    """基于 PostgreSQL AsyncSession + IndexingService + Elasticsearch HTTP 的真实隔离后端。"""

    def __init__(self, db: Any, *, es_url: str | None = None) -> None:
        self._db = db
        self._es_url = (es_url or settings.ELASTICSEARCH_URL).rstrip("/")

    async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None:
        from app.models.knowledge_base import KnowledgeBase

        row = await self._db.get(KnowledgeBase, kb_id)
        if row is None or row.tenant_id != tenant_id:
            return None
        return {
            "id": row.id,
            "tenant_id": row.tenant_id,
            "name": row.name,
            "description": row.description,
            "split_strategy": row.split_strategy,
            "settings": dict(row.settings or {}),
        }

    async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]:
        from sqlalchemy import delete

        from app.db.transaction import async_transaction
        from app.models.chunk import Chunk
        from app.models.document import Document
        from app.models.knowledge_base import KnowledgeBase

        async with async_transaction(self._db):
            chunk_count = int(
                (
                    await self._db.execute(
                        delete(Chunk).where(
                            Chunk.tenant_id == tenant_id,
                            Chunk.kb_id == kb_id,
                        )
                    )
                ).rowcount
                or 0
            )
            doc_count = int(
                (
                    await self._db.execute(
                        delete(Document).where(
                            Document.tenant_id == tenant_id,
                            Document.kb_id == kb_id,
                        )
                    )
                ).rowcount
                or 0
            )
            kb_count = int(
                (
                    await self._db.execute(
                        delete(KnowledgeBase).where(
                            KnowledgeBase.tenant_id == tenant_id,
                            KnowledgeBase.id == kb_id,
                        )
                    )
                ).rowcount
                or 0
            )
        return {"chunks": chunk_count, "documents": doc_count, "knowledge_bases": kb_count}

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
        from app.db.transaction import async_transaction
        from app.models.knowledge_base import KnowledgeBase

        existing = await self._db.get(KnowledgeBase, kb_id)
        if existing is not None:
            if existing.tenant_id != tenant_id or existing.split_strategy != split_strategy:
                raise ValueError(
                    f"隔离知识库 {kb_id} 已存在但配置冲突 "
                    f"(tenant={existing.tenant_id!r}, strategy={existing.split_strategy!r})"
                )
            if existing.name != name or existing.description != description:
                async with async_transaction(self._db):
                    existing.name = name
                    existing.description = description
            return
        async with async_transaction(self._db):
            self._db.add(
                KnowledgeBase(
                    id=kb_id,
                    tenant_id=tenant_id,
                    name=name,
                    description=description,
                    split_strategy=split_strategy,
                    allowed_formats=resolve_formats(split_strategy, None),
                    settings={"chunk_size": chunk_size},
                )
            )

    async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]:
        from sqlalchemy import select

        from app.models.document import Document, DocumentStatus

        rows = (
            (
                await self._db.execute(
                    select(Document.id).where(
                        Document.tenant_id == tenant_id,
                        Document.kb_id == kb_id,
                        Document.status == DocumentStatus.SUCCESS,
                    )
                )
            )
            .scalars()
            .all()
        )
        return {str(r) for r in rows}

    async def upsert_queued_document(
        self,
        *,
        tenant_id: str,
        kb_id: str,
        document_id: str,
        title: str,
        content: str,
    ) -> None:
        from app.db.base import now
        from app.db.transaction import async_transaction
        from app.models.document import Document, DocumentStatus

        row = await self._db.get(Document, document_id)
        async with async_transaction(self._db):
            if row is None:
                self._db.add(
                    Document(
                        id=document_id,
                        tenant_id=tenant_id,
                        kb_id=kb_id,
                        title=title,
                        content=content,
                        source_type="markdown",
                        status=DocumentStatus.QUEUED,
                        index_claimed_at=None,
                    )
                )
            else:
                row.kb_id = kb_id
                row.title = title
                row.content = content
                row.status = DocumentStatus.QUEUED
                row.index_claimed_at = None
                row.error_message = None
                row.updated_at = now()

    async def index_document(
        self,
        *,
        tenant_id: str,
        kb_id: str,
        document_id: str,
        index_name: str,
    ) -> int:
        from app.services.indexing_service import IndexingService

        with pinned_eval_index(index_name):
            return int(await IndexingService().index_existing_document(self._db, document_id))

    async def index_exists(self, index_name: str) -> bool:
        import httpx

        assert_eval_index(index_name)
        if not self._es_url:
            return False
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(f"{self._es_url}/{index_name}/_mapping")
            if resp.status_code != 200:
                return False
            try:
                body = resp.json()
                props = next(iter(body.values())).get("mappings", {}).get("properties", {})
                # 防止 ES 无 mapping 动态自动建表把 kb_id / tenant_id 映射成 text（导致 term 过滤恒为 0 命中）
                return (
                    isinstance(props, dict)
                    and (props.get("kb_id") or {}).get("type") == "keyword"
                    and (props.get("tenant_id") or {}).get("type") == "keyword"
                )
            except Exception:  # noqa: BLE001
                return False

    async def delete_index(self, index_name: str) -> str:
        import httpx

        from app.providers.keyword_search import aclose_keyword_search_provider

        assert_eval_index(index_name)
        # 删索引前先关闭并清空进程内缓存的 ES Provider（清掉 _index_ready=True），
        # 确保重建时强制执行 ensure_index 写入显式 mapping（kb_id=keyword, ik_max_word）。
        await aclose_keyword_search_provider()
        if not self._es_url:
            return "absent"
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.delete(f"{self._es_url}/{index_name}")
            if resp.status_code == 200:
                return f"deleted({index_name})"
            if resp.status_code == 404:
                return "absent"
            raise RuntimeError(f"删除评测索引 {index_name} 失败: {resp.status_code} {resp.text}")


async def prepare_eval_scope(
    backend: EvalIsolationBackend,
    scope: EvalIsolationScope,
    corpus: Mapping[str, str],
    *,
    rebuild: bool = False,
) -> PreparedEvalScope:
    """准备评测隔离空间：支持缓存复用（``rebuild=False``）与幂等重建（``rebuild=True``）。"""
    assert_eval_index(scope.index_name)

    doc_id_to_stem = {
        eval_document_id(scope.dataset_id, scope.split_strategy, stem): stem
        for stem in sorted(corpus)
    }
    expected_doc_ids = set(doc_id_to_stem)

    kb_name, kb_description = resolve_kb_profile(scope.dataset_id)

    if not rebuild:
        existing_kb = await backend.get_kb(scope.tenant_id, scope.kb_id)
        if (
            existing_kb is not None
            and existing_kb.get("split_strategy") == scope.split_strategy
            and (existing_kb.get("settings") or {}).get("chunk_size") == scope.chunk_size
        ):
            ready_ids = await backend.list_ready_doc_ids(scope.tenant_id, scope.kb_id)
            if expected_doc_ids.issubset(ready_ids) and await backend.index_exists(
                scope.index_name
            ):
                if (
                    existing_kb.get("name") != kb_name
                    or existing_kb.get("description") != kb_description
                ):
                    await backend.ensure_kb(
                        tenant_id=scope.tenant_id,
                        kb_id=scope.kb_id,
                        name=kb_name,
                        description=kb_description,
                        split_strategy=scope.split_strategy,
                        chunk_size=scope.chunk_size,
                    )
                return PreparedEvalScope(
                    scope=scope,
                    reused=True,
                    indexed_docs=0,
                    deleted_counts={},
                    doc_id_to_stem=doc_id_to_stem,
                )

    deleted_counts: dict[str, int] = {}
    if rebuild:
        await backend.delete_index(scope.index_name)
        deleted_counts = await backend.delete_scope_data(scope.tenant_id, scope.kb_id)
    else:
        existing_kb = await backend.get_kb(scope.tenant_id, scope.kb_id)
        if existing_kb is not None and (
            existing_kb.get("split_strategy") != scope.split_strategy
            or (existing_kb.get("settings") or {}).get("chunk_size") != scope.chunk_size
        ):
            await backend.delete_index(scope.index_name)
            deleted_counts = await backend.delete_scope_data(scope.tenant_id, scope.kb_id)
        elif existing_kb is not None and not await backend.index_exists(scope.index_name):
            # 知识库已存在但 ES 索引缺失或 mapping 损坏（如动态建表把 kb_id 映成 text）：强制先删再重建显式 mapping
            await backend.delete_index(scope.index_name)

    await backend.ensure_kb(
        tenant_id=scope.tenant_id,
        kb_id=scope.kb_id,
        name=kb_name,
        description=kb_description,
        split_strategy=scope.split_strategy,
        chunk_size=scope.chunk_size,
    )

    for doc_id, stem in doc_id_to_stem.items():
        await backend.upsert_queued_document(
            tenant_id=scope.tenant_id,
            kb_id=scope.kb_id,
            document_id=doc_id,
            title=stem,
            content=corpus[stem],
        )

    indexed = 0
    for doc_id in doc_id_to_stem:
        await backend.index_document(
            tenant_id=scope.tenant_id,
            kb_id=scope.kb_id,
            document_id=doc_id,
            index_name=scope.index_name,
        )
        indexed += 1

    return PreparedEvalScope(
        scope=scope,
        reused=False,
        indexed_docs=indexed,
        deleted_counts=deleted_counts,
        doc_id_to_stem=doc_id_to_stem,
    )
