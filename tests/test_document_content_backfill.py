"""#170 · 正文缺失候选查询仓储层测试（原 CLI 包装脚本已随 #299 移除）。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db.base import now
from app.repositories import document_repository
from app.utils.status import DocumentStatus

TENANT_ID = settings.DEV_TENANT_ID
KB_ID = "kb-1"
OTHER_KB_ID = "kb-2"

_SOURCE_TEXT = "落盘文件里的正文：签收后 7 天内可申请无理由退款。\n"

#: **升级前**（``f2b8d4a6c913``）的 ``documents`` 形状。
_OLD_DOCUMENTS = sa.Table(
    "documents",
    sa.MetaData(),
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("tenant_id", sa.String(64), nullable=False),
    sa.Column("kb_id", sa.String(36), nullable=False),
    sa.Column("title", sa.String(512), nullable=False),
    sa.Column("content", sa.Text(), nullable=False),
    sa.Column("source_type", sa.String(32), nullable=False),
    sa.Column("source_file_path", sa.String(1024), nullable=True),
    sa.Column("source_filename", sa.String(512), nullable=True),
    sa.Column("status", sa.Integer(), nullable=False),
    sa.Column("error_message", sa.Text(), nullable=True),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.Column("updated_at", sa.DateTime(), nullable=False),
    sa.Column("index_claimed_at", sa.DateTime(), nullable=True),
    sa.Column("doc_version", sa.Integer(), nullable=False, server_default="1"),
)


@pytest.fixture
def pre_migration_engine(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'pre-migration.sqlite3').as_posix()}")
    _OLD_DOCUMENTS.create(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def document_db(pre_migration_engine: Engine) -> Iterator[Session]:
    session = sessionmaker(bind=pre_migration_engine)()
    try:
        yield session
    finally:
        session.close()


def _seed(
    db: Session,
    document_id: str,
    *,
    content: str = "",
    kb_id: str = KB_ID,
    tenant_id: str = TENANT_ID,
    source_file_path: str | None = None,
    created_at: datetime | None = None,
) -> None:
    moment = created_at or now()
    db.execute(
        _OLD_DOCUMENTS.insert().values(
            id=document_id,
            tenant_id=tenant_id,
            kb_id=kb_id,
            title=document_id,
            content=content,
            source_type="text",
            source_file_path=source_file_path,
            source_filename="notes.txt",
            status=int(DocumentStatus.SUCCESS),
            created_at=moment,
            updated_at=moment,
            doc_version=1,
        )
    )
    db.commit()


def _ordered(base: datetime, seconds: int) -> datetime:
    return base + timedelta(seconds=seconds)


def test_list_missing_content_returns_only_blank_documents(document_db: Session) -> None:
    """候选就是「正文为空」的那些行：已经有正文的一个都不该被扫出来。"""

    _seed(document_db, "doc-blank", source_file_path="tenant_demo/doc-blank.txt")
    _seed(document_db, "doc-filled", content=_SOURCE_TEXT)
    _seed(document_db, "doc-blank-other-kb", kb_id=OTHER_KB_ID)

    found = {doc.id for doc in document_repository.list_missing_content(document_db)}

    assert found == {"doc-blank", "doc-blank-other-kb"}


def test_list_missing_content_can_be_narrowed_by_kb_and_capped(document_db: Session) -> None:
    """``kb_id`` 收窄范围、``limit`` 收敛条数。"""

    base = now()
    _seed(document_db, "doc-a", kb_id=KB_ID, created_at=base)
    _seed(document_db, "doc-b", kb_id=KB_ID, created_at=_ordered(base, 1))
    _seed(document_db, "doc-c", kb_id=OTHER_KB_ID, created_at=_ordered(base, 2))

    only_kb = document_repository.list_missing_content(document_db, kb_id=KB_ID)
    capped = document_repository.list_missing_content(document_db, kb_id=KB_ID, limit=1)

    assert {doc.id for doc in only_kb} == {"doc-a", "doc-b"}
    assert len(capped) == 1


def test_list_missing_content_returns_a_named_row_of_the_columns_needed(
    document_db: Session,
) -> None:
    """候选是具名结构、不是 ORM 实体。"""

    _seed(document_db, "doc-blank", source_file_path="tenant_demo/doc-blank.txt")

    (candidate,) = document_repository.list_missing_content(document_db)

    assert isinstance(candidate, document_repository.MissingContentDocument)
    assert (candidate.id, candidate.tenant_id, candidate.kb_id) == (
        "doc-blank",
        TENANT_ID,
        KB_ID,
    )
    assert candidate.content == ""
    assert candidate.source_type == "text"
    assert candidate.source_file_path == "tenant_demo/doc-blank.txt"
    assert candidate.source_filename == "notes.txt"
