"""写路径的「索引代」（现场九·第二步）：每次索引新开一代，并把文档指针推到那一代。

## 这一步修的是什么

第一步只加了列并回填。写路径没跟上的后果，在真栈上量到过：重建一个库之后，`v2` 与 `v3`
两批切片**都标着第 1 代**（新切片拿的是列缺省值），于是既没法做「保留最近 2 代」的回收，
也没法做「单篇切回上一代」——两代的东西长得一模一样。

所以这一步只做一件事：**每跑一次索引就新开一代**，并在**同一笔事务**里把文档的当前代推上去。

## 为什么「新开一代」而不是「覆盖当前代」

覆盖会让上一份产物消失：既没有回滚的落点，也没法回答「换成新切法之后那几条答案变差，是因为
切法变了还是内容变了」。两份产物必须同时在库里才比得了。代价是存储随重建次数增长，由保留
策略（保留最近 N 代）收口。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from app.models.chunk import DEFAULT_GENERATION, Chunk
from app.models.document import Document
from app.repositories import document_repository
from app.services.index_generation import FIRST_GENERATION, next_generation


class _RecordingSession:
    """只记下发出去的语句：这一层要断言的是「发了什么 UPDATE」，不是库里的效果。"""

    def __init__(self) -> None:
        self.statements: list[Any] = []

    async def execute(self, statement: Any, *_args: Any, **_kwargs: Any) -> Any:
        self.statements.append(statement)
        return None


def test_the_first_product_is_the_first_generation() -> None:
    """「还没有任何一代」从第一代起算——与迁移回填的口径同一个号。

    两边不同源的话，回填过的文档第一次重建就跳号，而跳号不报错，只是让「保留最近 N 代」
    的窗口算错一格（少留或多留一份产物）。
    """

    assert next_generation(None) == FIRST_GENERATION == DEFAULT_GENERATION


def test_every_run_advances_one_generation() -> None:
    assert next_generation(1) == 2
    assert next_generation(7) == 8


@pytest.mark.parametrize("current", [None, 1, 9])
def test_the_next_generation_is_always_strictly_greater(current: int | None) -> None:
    """新的一代必须严格大于当前代：等于就会让「覆盖」伪装成「新开一代」。"""

    assert next_generation(current) > (current or 0)


def test_advancing_the_pointer_writes_both_columns_in_one_statement() -> None:
    """一代指针与设置指纹写在**同一条 UPDATE** 里。

    分开写（两条语句）就多了一个「指针已动、指纹还是旧的」的窗口，而那个窗口里界面显示的
    「这一篇是最新的」是假的——它恰恰会让人停止更新，于是错的那一版永远留在线上。
    """

    session = _RecordingSession()

    asyncio.run(
        document_repository.advance_index_generation(
            session,  # type: ignore[arg-type]
            "doc-1",
            tenant_id="tenant-a",
            generation=3,
            settings_hash="fingerprint-abc",
        )
    )

    assert len(session.statements) == 1, "指针与指纹必须同一条语句"
    statement = session.statements[0]
    compiled = str(statement.compile(compile_kwargs={"literal_binds": True}))
    assert statement.is_update
    assert statement.table.name == Document.__table__.name
    assert "current_index_generation=3" in compiled
    assert "settings_hash='fingerprint-abc'" in compiled
    # 租户条件不是装饰：少了它，一次 id 猜测就能改别人的指针。
    assert "tenant_id = 'tenant-a'" in compiled


def test_the_chunk_carries_the_generation_it_was_built_as() -> None:
    """切片上那一列是**真实列**（不是 JSONB 里的键），写入侧显式给值。

    让它走列缺省值是第一步留下的坑：所有产物都变成「第 1 代」，两代分不开。
    """

    assert Chunk.__table__.c.generation.nullable is False
    assert Chunk.__table__.c.generation.default.arg == DEFAULT_GENERATION


def test_the_statement_targets_only_the_generation_columns() -> None:
    """这条 UPDATE 只碰两列：它跑在索引的热路径上，多写一列就多一份与别处打架的机会。"""

    session = _RecordingSession()

    asyncio.run(
        document_repository.advance_index_generation(
            session,  # type: ignore[arg-type]
            "doc-1",
            tenant_id="tenant-a",
            generation=2,
            settings_hash=None,
        )
    )

    statement = session.statements[0]
    assert statement.is_update
    assert {column.name for column in statement._values} == {
        "current_index_generation",
        "settings_hash",
    }


@pytest.mark.asyncio
async def test_concurrent_kb_settings_change_during_embedding_stamps_old_snapshot_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """切块后、嵌入期间知识库设置被并发修改：Tx2 写入的 settings_hash 必须是切块前快照的指纹。

    否则旧切片会被错标成新设置的指纹，文档在界面上显示「最新」却永远不会被重建（TOCTOU）。
    """

    from types import SimpleNamespace

    from app.core.config import settings
    from app.db.base import now
    from app.models.knowledge_base import SPLIT_STRUCTURE
    from app.models.plan import PLAN_FREE, PLAN_PRESETS
    from app.repositories import document_version_repository, knowledge_base_repository
    from app.services import chunk_ledger, indexing_service, static_quota
    from app.services.index_generation import settings_fingerprint
    from tests.fake_db import AsyncRecordingSession

    old_params = {
        "split_strategy": SPLIT_STRUCTURE,
        "chunk_size": 512,
        "chunk_overlap": 50,
        "section_part_max_chars": 2000,
    }
    new_params = {
        "split_strategy": SPLIT_STRUCTURE,
        "chunk_size": 800,
        "chunk_overlap": 120,
        "section_part_max_chars": 2000,
    }
    current_kb_params = dict(old_params)

    doc = SimpleNamespace(
        id="doc-toctou",
        tenant_id="tenant-a",
        kb_id="kb-1",
        title="TOCTOU.md",
        content="# 章节\n\n这是一段用于验证并发改配置快照指纹的正文内容。",
        source_type="markdown",
        source_file_path=None,
        source_filename="TOCTOU.md",
        status=4,
        current_version=1,
        current_index_generation=1,
        settings_hash=None,
    )

    class _MutatingEmbeddings:
        async def embed_texts(self, texts: list[str]) -> list[list[float]]:
            # 模拟嵌入耗时期间管理员并发修改了知识库切块参数。
            current_kb_params.update(new_params)
            return [[0.1, 0.2] for _ in texts]

    class _MemoryStore:
        async def delete_by_document_id(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        async def add_chunks(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    recorded_hashes: list[str | None] = []

    async def _get_doc(_db: Any, _doc_id: str) -> Any:
        return doc

    async def _claim(*_args: Any, **_kwargs: Any) -> Any:
        return now()

    async def _holds(*_args: Any, **_kwargs: Any) -> bool:
        return True

    async def _get_split_config(*_args: Any, **_kwargs: Any) -> tuple[str, int, int, int]:
        return (
            str(current_kb_params["split_strategy"]),
            int(current_kb_params["chunk_size"]),
            int(current_kb_params["chunk_overlap"]),
            int(current_kb_params["section_part_max_chars"]),
        )

    async def _get_fingerprint(*_args: Any, **_kwargs: Any) -> str | None:
        return settings_fingerprint(current_kb_params)

    async def _advance(
        _db: Any, _doc_id: str, *, tenant_id: str, generation: int, settings_hash: str | None
    ) -> None:
        recorded_hashes.append(settings_hash)

    async def _update_status(*_args: Any, **_kwargs: Any) -> int:
        return 1

    async def _noop(*_args: Any, **_kwargs: Any) -> Any:
        return None

    monkeypatch.setattr(document_repository, "get_by_id", _get_doc)
    monkeypatch.setattr(document_repository, "try_claim_for_indexing_async", _claim)
    monkeypatch.setattr(document_repository, "holds_index_claim_async", _holds)
    monkeypatch.setattr(document_repository, "update_token_count", _noop)
    monkeypatch.setattr(document_repository, "advance_index_generation", _advance)
    monkeypatch.setattr(document_repository, "update_status", _update_status)
    monkeypatch.setattr(document_version_repository, "get_by_version", _noop)
    monkeypatch.setattr(document_version_repository, "create", _noop)
    monkeypatch.setattr(knowledge_base_repository, "get_split_config", _get_split_config)
    monkeypatch.setattr(knowledge_base_repository, "get_settings_fingerprint", _get_fingerprint)
    monkeypatch.setattr(static_quota, "ensure_kb_token_quota", _noop)
    monkeypatch.setattr(chunk_ledger, "charge_chunk_tokens", _noop)
    monkeypatch.setattr(settings, "SECTION_CONTEXT_ENABLED", False)

    service = indexing_service.IndexingService(
        splitter=None,
        embeddings=_MutatingEmbeddings(),
        stores=[_MemoryStore()],
    )
    monkeypatch.setattr(service, "_heartbeat", _noop)
    monkeypatch.setattr(service, "_plan_of", lambda *_a, **_kw: _async_val(PLAN_PRESETS[PLAN_FREE]))

    await service.index_existing_document(AsyncRecordingSession(), doc.id)  # type: ignore[arg-type]

    expected_old = settings_fingerprint(old_params)
    expected_new = settings_fingerprint(new_params)
    assert expected_old != expected_new
    assert recorded_hashes == [expected_old], (
        "Tx2 必须写入切块前快照计算出的旧指纹，绝不能在嵌入完成后重查新设置导致误标最新"
    )


async def _async_val(val: Any) -> Any:
    return val
