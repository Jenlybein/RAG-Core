"""「最近检索」列表不许把**切片计量行**列成一次检索。

## 为什么这条值得钉住

`usage_events` 同时装两样东西（ADR-0021 / ADR-0035）：每一次**检索**的结构记录，以及每一次
**索引成功**时的一条切片计量行（`endpoint = "index"`，用来算「今日切块额度」）。

计量行上的检索侧读数列是「不成立」的（`top_k = 0`、`latency_ms = 0`、`kb_ids = []`），理由
写在 `app/services/chunk_ledger.py` 里。把它们列进「检索记录」页，界面上就是一片
「0 库 / 0 耗时」——真实撞见过：一次批量重建之后，列表被十条计量行刷满，人以为检索全坏了。

用量页读的是另一套聚合（`console_usage`），少这几行不影响任何口径。
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.repositories import retrieval_trace_repository
from app.repositories.retrieval_trace_repository import INDEX_ENDPOINT

TENANT = "tenant_demo"

#: 与 `app/models/usage_event.py` 逐列对齐的最小真表（只留本用例用到的列）。
USAGE_EVENTS_DDL = """
CREATE TABLE usage_events (
    id VARCHAR(36) NOT NULL PRIMARY KEY,
    trace_id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    key_id VARCHAR(36),
    endpoint VARCHAR(32),
    code INTEGER NOT NULL DEFAULT 0,
    meter_r INTEGER NOT NULL DEFAULT 0,
    meter_rr INTEGER NOT NULL DEFAULT 0,
    meter_chunk INTEGER NOT NULL DEFAULT 0,
    meter_llm INTEGER NOT NULL DEFAULT 0,
    kb_ids TEXT,
    index_generations TEXT,
    doc_versions TEXT,
    chunk_ids TEXT,
    missing_generation_documents INTEGER NOT NULL DEFAULT 0,
    top_k INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    degraded_reason VARCHAR(64),
    empty_reason VARCHAR(64)
)
"""


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as connection:
        await connection.execute(text(USAGE_EVENTS_DDL))
    async with AsyncSession(engine) as db:
        try:
            yield db
        finally:
            await db.rollback()
    await engine.dispose()


async def _row(
    db: AsyncSession,
    row_id: str,
    *,
    endpoint: str | None,
    created_at: str,
    tenant_id: str = TENANT,
) -> None:
    await db.execute(
        text(
            "INSERT INTO usage_events (id, trace_id, tenant_id, endpoint, created_at, latency_ms) "
            "VALUES (:id, :trace, :tenant, :endpoint, :created, 12)"
        ),
        {
            "id": row_id,
            "trace": "0" * 32,
            "tenant": tenant_id,
            "endpoint": endpoint,
            "created": created_at,
        },
    )


def test_the_index_endpoint_marker_matches_the_ledger() -> None:
    """仓储层那个字面量必须与计量写入方的常量一致：改名不会报错，只会静默漏过滤。"""

    from app.services import chunk_ledger

    assert INDEX_ENDPOINT == chunk_ledger.INDEX_ENDPOINT


@pytest.mark.asyncio
async def test_metring_rows_are_not_listed_as_recent_retrievals(
    session: AsyncSession,
) -> None:
    await _row(session, "meter-1", endpoint=INDEX_ENDPOINT, created_at="2026-01-01 00:00:02")
    await _row(session, "retrieval-1", endpoint="retrieve", created_at="2026-01-01 00:00:01")
    await _row(session, "meter-2", endpoint=INDEX_ENDPOINT, created_at="2026-01-01 00:00:03")
    await session.commit()

    rows = await retrieval_trace_repository.list_recent_for_tenant(
        session, tenant_id=TENANT, limit=10
    )

    assert [row.id for row in rows] == ["retrieval-1"], (
        "计量行（endpoint=index）不是一次检索，不该出现在检索记录页"
    )


@pytest.mark.asyncio
async def test_a_tenant_still_only_sees_its_own_rows(session: AsyncSession) -> None:
    """过滤计量行不许顺手放宽租户边界（这两条改的是同一个 WHERE）。"""

    await _row(session, "mine", endpoint="retrieve", created_at="2026-01-01 00:00:01")
    await _row(
        session, "theirs", endpoint="retrieve", created_at="2026-01-01 00:00:02", tenant_id="other"
    )
    await session.commit()

    rows = await retrieval_trace_repository.list_recent_for_tenant(
        session, tenant_id=TENANT, limit=10
    )

    assert [row.id for row in rows] == ["mine"]


@pytest.mark.asyncio
async def test_the_list_is_still_newest_first_and_capped(session: AsyncSession) -> None:
    """顺序与上限这两条既有的性质没被这次过滤改坏。"""

    for index in range(3):
        await _row(
            session,
            f"retrieval-{index}",
            endpoint="retrieve",
            created_at=f"2026-01-01 00:00:0{index}",
        )
    await session.commit()

    rows = await retrieval_trace_repository.list_recent_for_tenant(
        session, tenant_id=TENANT, limit=2
    )

    assert [row.id for row in rows] == ["retrieval-2", "retrieval-1"]


@pytest.mark.asyncio
async def test_historical_rows_with_null_endpoint_are_not_dropped(
    session: AsyncSession,
) -> None:
    """历史检索行的 ``endpoint`` 为 ``NULL``，排除 ``index`` 时绝不能顺手把 NULL 吞掉。"""

    await _row(session, "legacy-null", endpoint=None, created_at="2026-01-01 00:00:01")
    await _row(session, "meter-index", endpoint=INDEX_ENDPOINT, created_at="2026-01-01 00:00:02")
    await _row(session, "modern-retrieve", endpoint="retrieve", created_at="2026-01-01 00:00:03")
    await session.commit()

    rows = await retrieval_trace_repository.list_recent_for_tenant(
        session, tenant_id=TENANT, limit=10
    )

    assert [row.id for row in rows] == ["modern-retrieve", "legacy-null"]
