"""#284 · 文档版本零中断原子切换（pending_version）、格式/大小校验与失败保底。

验证核心不变量：
1. 新建版本（文件 / 在线正文）与回滚在入队与构建期间保持 ``current_version``、
   ``current_index_generation``、``content`` 与 ES ``is_current`` 全部指向旧在线版本，
   只推进 ``pending_version`` 并置 ``QUEUED``；
2. Worker Tx2 写完新切片后在单笔事务内原子切换 ``current_version``、``current_index_generation``、
   ``pending_version=None``、``content`` / ``source_file_path`` / ``source_type`` 与版本状态，
   并在提交后翻转 ES ``is_current``；
3. 新版本构建失败时，旧在线版本指针与索引版本丝毫不动，保留 ``pending_version`` 供前端展示与一键重试；
4. ``create_version`` 校验知识库 ``allowed_formats``（20028）与 ``DOCUMENT_MAX_SIZE_MB`` 前置拦截（20026）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.exceptions import AppError, ErrorCode
from app.db.transaction import async_transaction
from app.models.document import Document
from app.models.document_version import DocumentVersion
from app.models.plan import Plan
from app.models.tenant import Tenant
from app.services import document_version_service, keyword_draft
from app.services.indexing_service import IndexingService
from app.tasks.indexing import _mark_failed
from app.utils.checksum import checksum_of
from app.utils.status import DocumentStatus
from app.utils.text_splitter import SplitPiece
from tests.support.sqlite_schema import KNOWLEDGE_BASES_DDL

TENANT_ID = "tenant-atomic"
KB_ID = "kb-atomic"
DOC_ID = "doc-atomic"
V1_CONTENT = "# 第 1 版\n\n线上正在服务的正文。"
V2_CONTENT = "# 第 2 版\n\n更新后的新正文。"


class _StubSplitter:
    def split(self, text_body: str) -> list[SplitPiece]:
        return [SplitPiece(text=text_body, metadata={"heading_path": "正文"})]


class _StubEmbeddings:
    def __init__(self, *, fail: bool = False) -> None:
        self._fail = fail

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if self._fail:
            raise AppError(ErrorCode.EMBEDDING_FAILED, "upstream embedding error")
        return [[0.5] * 3 for _ in texts]

    async def embed_query(self, _query: str) -> list[float]:
        raise AssertionError("indexing should not call embed_query")


class _RecordingStore:
    def __init__(self) -> None:
        self.purged: list[dict[str, Any]] = []
        self.written: list[list[dict[str, Any]]] = []

    async def delete_by_document_id(
        self,
        _db: Any,
        document_id: str,
        *,
        tenant_id: str,
        doc_version: int | None = None,
        generation: int | None = None,
    ) -> None:
        self.purged.append(
            {
                "document_id": document_id,
                "tenant_id": tenant_id,
                "doc_version": doc_version,
                "generation": generation,
            }
        )

    async def add_chunks(self, _db: Any, chunks: list[dict[str, Any]]) -> None:
        self.written.append(list(chunks))


@pytest_asyncio.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    db_path = tmp_path / "atomic.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.execute(text(KNOWLEDGE_BASES_DDL))
        await conn.run_sync(Document.__table__.create)
        await conn.run_sync(DocumentVersion.__table__.create)
        await conn.run_sync(Tenant.__table__.create)
        await conn.run_sync(Plan.__table__.create)

    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_PATH", str(tmp_path / "uploads"))
    sessions = async_sessionmaker(bind=engine, expire_on_commit=False)

    async with sessions() as seed:
        await seed.execute(
            text(
                "INSERT INTO knowledge_bases "
                "(id, tenant_id, name, split_strategy, allowed_formats, settings, created_at, updated_at) "
                "VALUES (:id, :tenant_id, '测试库', 'structure', '[\"markdown\", \"text\"]', "
                '\'{"chunk_size": 512, "chunk_overlap": 50, "section_part_max_chars": 2000}\', '
                "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            ),
            {"id": KB_ID, "tenant_id": TENANT_ID},
        )
        seed.add(
            Document(
                id=DOC_ID,
                tenant_id=TENANT_ID,
                kb_id=KB_ID,
                title="操作手册",
                content=V1_CONTENT,
                source_type="markdown",
                source_file_path=f"{TENANT_ID}/{DOC_ID}.v1.md",
                source_filename="v1.md",
                status=DocumentStatus.SUCCESS,
                current_version=1,
                pending_version=None,
                current_index_generation=1,
            )
        )
        seed.add(
            DocumentVersion(
                id="ver-1",
                document_id=DOC_ID,
                version=1,
                content=V1_CONTENT,
                source_file_path=f"{TENANT_ID}/{DOC_ID}.v1.md",
                checksum=checksum_of(V1_CONTENT),
                status="current",
                created_at=datetime(2026, 11, 1, 0, 0, 0),
            )
        )
        await seed.commit()

    try:
        yield SimpleNamespace(sessions=sessions, storage=tmp_path / "uploads")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_create_version_keeps_live_pointer_until_worker_tx2_commits(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, _offline_dispatch: Any
) -> None:
    """新建 v2 入队时旧在线 v1 保持生效，ES 不提前翻标；Worker Tx2 成功后原子切换并翻 ES。"""

    flips: list[dict[str, Any]] = []

    async def _record_flip(**kwargs: Any) -> None:
        flips.append(dict(kwargs))

    monkeypatch.setattr(keyword_draft, "flip_current_draft_after_commit", _record_flip)

    async with env.sessions() as db:
        async with async_transaction(db):
            receipt = await document_version_service.create_version(
                db,
                tenant_id=TENANT_ID,
                document_id=DOC_ID,
                filename="handbook_v2.txt",
                data=V2_CONTENT.encode("utf-8"),
            )

    assert receipt["version"] == 2
    assert receipt["previous_version"] == 1
    assert receipt["status"] == DocumentStatus.QUEUED
    assert flips == [], "入队阶段绝不提前翻转 ES is_current"

    index_calls, _ = _offline_dispatch
    assert [c["kwargs"]["doc_version"] for c in index_calls] == [2]

    # 入队后、Worker 执行前：旧在线版本 v1 丝毫未动
    async with env.sessions() as check:
        doc = await check.get(Document, DOC_ID)
        assert doc is not None
        assert doc.current_version == 1
        assert doc.pending_version == 2
        assert doc.current_index_generation == 1
        assert doc.content == V1_CONTENT
        assert doc.source_type == "markdown"
        assert doc.source_file_path == f"{TENANT_ID}/{DOC_ID}.v1.md"
        assert doc.status == DocumentStatus.QUEUED
        rows = list(
            (
                await check.execute(
                    select(DocumentVersion)
                    .where(DocumentVersion.document_id == DOC_ID)
                    .order_by(DocumentVersion.version)
                )
            ).scalars()
        )
        assert [(r.version, r.status) for r in rows] == [(1, "current"), (2, "archived")]

    # Worker 完成索引 -> Tx2 原子切换
    store = _RecordingStore()
    service = IndexingService(
        splitter=_StubSplitter(),
        embeddings=_StubEmbeddings(),
        stores=[store],
    )
    async with env.sessions() as worker_db:
        written_count = await service.index_existing_document(worker_db, DOC_ID, doc_version=2)

    assert written_count == 1
    assert flips == [{"document_id": DOC_ID, "tenant_id": TENANT_ID, "doc_version": 2}]

    async with env.sessions() as after:
        doc = await after.get(Document, DOC_ID)
        assert doc is not None
        assert doc.current_version == 2
        assert doc.pending_version is None
        assert doc.current_index_generation == 2
        assert doc.content == V2_CONTENT
        assert doc.source_type == "text"
        assert doc.source_file_path is not None and ".v2.txt" in doc.source_file_path
        assert doc.status == DocumentStatus.SUCCESS
        rows = list(
            (
                await after.execute(
                    select(DocumentVersion)
                    .where(DocumentVersion.document_id == DOC_ID)
                    .order_by(DocumentVersion.version)
                )
            ).scalars()
        )
        assert [(r.version, r.status) for r in rows] == [(1, "archived"), (2, "current")]


@pytest.mark.asyncio
async def test_failed_pending_version_preserves_live_version_and_allows_retry(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """v2 索引失败时，v1 继续在线可检索且 pending_version=2 保留；重试成功后原子切到 v2。"""

    flips: list[dict[str, Any]] = []

    async def _record_flip(**kwargs: Any) -> None:
        flips.append(dict(kwargs))

    monkeypatch.setattr(keyword_draft, "flip_current_draft_after_commit", _record_flip)

    async with env.sessions() as db:
        async with async_transaction(db):
            await document_version_service.create_version(
                db, tenant_id=TENANT_ID, document_id=DOC_ID, content=V2_CONTENT
            )

    failing_service = IndexingService(
        splitter=_StubSplitter(),
        embeddings=_StubEmbeddings(fail=True),
        stores=[_RecordingStore()],
    )
    async with env.sessions() as worker_db:
        with pytest.raises(AppError) as caught:
            await failing_service.index_existing_document(worker_db, DOC_ID, doc_version=2)
        assert caught.value.code is ErrorCode.EMBEDDING_FAILED
        await _mark_failed(worker_db, DOC_ID, caught.value)

    assert flips == [], "失败时绝不翻转 ES is_current"
    async with env.sessions() as check:
        doc = await check.get(Document, DOC_ID)
        assert doc is not None
        assert doc.status == DocumentStatus.FAILED
        assert doc.current_version == 1, "旧在线版本必须保持不动"
        assert doc.current_index_generation == 1, "旧在线索引版本必须保持不动"
        assert doc.pending_version == 2, "保留失败的待生效版本号供展示与重试"
        assert doc.content == V1_CONTENT

    # 重试（不传 doc_version 也会自动瞄准 pending_version=2）
    ok_service = IndexingService(
        splitter=_StubSplitter(),
        embeddings=_StubEmbeddings(fail=False),
        stores=[_RecordingStore()],
    )
    async with env.sessions() as worker_db:
        count = await ok_service.index_existing_document(worker_db, DOC_ID)

    assert count == 1
    assert flips == [{"document_id": DOC_ID, "tenant_id": TENANT_ID, "doc_version": 2}]
    async with env.sessions() as after:
        doc = await after.get(Document, DOC_ID)
        assert doc is not None
        assert doc.status == DocumentStatus.SUCCESS
        assert doc.current_version == 2
        assert doc.pending_version is None
        assert doc.current_index_generation == 2
        assert doc.content == V2_CONTENT


@pytest.mark.asyncio
async def test_create_version_enforces_kb_allowed_formats_and_size_before_parsing(
    env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """create_version 校验知识库 allowed_formats（20028）并在解析前校验文件大小（20026）。"""

    # 知识库只允许 markdown / text，上传 pdf 必须被 20028 拦截
    async with env.sessions() as db:
        with pytest.raises(AppError) as fmt_err:
            async with async_transaction(db):
                await document_version_service.create_version(
                    db,
                    tenant_id=TENANT_ID,
                    document_id=DOC_ID,
                    filename="bad.pdf",
                    data=b"%PDF-1.4 fake",
                )
        assert fmt_err.value.code is ErrorCode.UNSUPPORTED_DOCUMENT_FORMAT

    # 超大文件在 parse_uploaded_bytes 之前即被 20026 拦截
    parse_called = False

    def _boom_parse(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal parse_called
        parse_called = True
        raise AssertionError("oversized file should be rejected before parsing")

    monkeypatch.setattr(document_version_service, "parse_uploaded_bytes", _boom_parse)
    monkeypatch.setattr(settings, "DOCUMENT_MAX_SIZE_MB", 1)

    async with env.sessions() as db:
        with pytest.raises(AppError) as size_err:
            async with async_transaction(db):
                await document_version_service.create_version(
                    db,
                    tenant_id=TENANT_ID,
                    document_id=DOC_ID,
                    filename="huge.md",
                    data=b"x" * (1024 * 1024 + 1),
                )
        assert size_err.value.code is ErrorCode.FILE_TOO_LARGE
        assert parse_called is False
