"""归属索引的数据访问：唯一能碰 ``usage_events`` 表的一层。

**检索链路只写不读**。写侧只 ``flush`` 不 ``commit``（事务由 Service 收口，与其它仓储一致）。

读侧分两类边界：
- **租户侧读法必须带租户**（ADR-0006）：按 ``log_id`` / ``trace_id`` 点查以及租户列表搜索均把
  ``tenant_id`` 作为强制参数，跨租户与不存在同口径处理；
- **管理员只读读法**（``*_for_admin``）：仅由管理员路由（``get_console_admin`` 门禁）调用，
  用于全站检索记录搜索与跨租户只读瀑布排障。

**读写都只有异步一种**（第 11 步）：所有读法与写入均走 ``AsyncSession``。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    exists,
    func,
    literal,
    literal_column,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.api_key import ApiKey
from app.models.knowledge_base import KnowledgeBase
from app.models.retrieval_feedback import RetrievalFeedback
from app.models.tenant import Tenant
from app.models.usage_event import UsageEvent

#: 切片计量行的端点标记（与 `chunk_ledger.INDEX_ENDPOINT` 同一个字面量）。
#: 这里是仓储层，不 import 服务层：两处各写一个常量比在仓储里 import 服务更轻，
#: 而它们的取值由一条用例钉住（`tests/test_trace_recent_listing.py`）。
INDEX_ENDPOINT: Final[str] = "index"

ALLOWED_ENDPOINTS: Final[frozenset[str]] = frozenset(
    {"retrieve", "rewrite", "decompose", "research"}
)
ALLOWED_OUTCOMES: Final[frozenset[str]] = frozenset(
    {"ok", "error", "degraded", "empty", "abnormal"}
)
ALLOWED_RATINGS: Final[frozenset[str]] = frozenset(
    {"rated", "unrated", "low", "1", "2", "3", "4", "5"}
)
ALLOWED_SORTS: Final[frozenset[str]] = frozenset({"created_desc", "latency_desc", "score_asc"})


@dataclass(frozen=True)
class TraceSearchFilter:
    """检索记录多维搜索条件（租户与管理员共用同一份筛选契约）。"""

    q: str | None = None
    endpoint: str | None = None
    outcome: str | None = None
    code: int | None = None
    kb_id: str | None = None
    key_id: str | None = None
    rating: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    min_latency_ms: int | None = None
    sort: str = "created_desc"
    page: int = 1
    page_size: int = 20


@dataclass(frozen=True)
class TraceSearchRow:
    """单条检索记录与其人工评分/备注的联查行。"""

    event: UsageEvent
    score: int | None
    comment: str | None


@dataclass(frozen=True)
class TraceSearchSummary:
    """命中全集（非仅当前页）的汇总统计。"""

    total: int
    abnormal_count: int
    rated_count: int
    avg_latency_ms: int | None


@dataclass(frozen=True)
class TraceSearchPage:
    """分页结果与命中集汇总。"""

    rows: list[TraceSearchRow]
    total: int
    page: int
    page_size: int
    summary: TraceSearchSummary


def _excludes_index_endpoint() -> ColumnElement[bool]:
    """排除切片计量行（``endpoint = 'index'``），同时保留 ``endpoint IS NULL`` 的历史行。"""

    return or_(UsageEvent.endpoint.is_(None), UsageEvent.endpoint != INDEX_ENDPOINT)


def _error_expr() -> ColumnElement[bool]:
    """业务失败判据：``code`` 已知且非 0（历史 ``code IS NULL`` 不算失败）。"""

    return and_(UsageEvent.code.is_not(None), UsageEvent.code != 0)


def _degraded_expr() -> ColumnElement[bool]:
    return and_(UsageEvent.degraded_reason.is_not(None), UsageEvent.degraded_reason != "")


def _empty_expr() -> ColumnElement[bool]:
    return and_(UsageEvent.empty_reason.is_not(None), UsageEvent.empty_reason != "")


def _abnormal_expr() -> ColumnElement[bool]:
    return or_(_error_expr(), _degraded_expr(), _empty_expr())


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _kb_id_condition(db: AsyncSession, kb_id: str) -> ColumnElement[bool]:
    """按知识库 ID 匹配 ``usage_events.kb_ids`` 数组包含：PG 用 JSONB ``@>``，SQLite 用 ``json_each``。"""

    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else "postgresql"
    if dialect_name == "sqlite":
        return exists(
            select(literal(1))
            .select_from(func.json_each(func.coalesce(UsageEvent.kb_ids, "[]")))
            .where(literal_column("json_each.value") == kb_id)
        )
    return UsageEvent.kb_ids.contains([kb_id])


async def create(db: AsyncSession, trace: UsageEvent) -> UsageEvent:
    """写入一行归属索引：只 ``add`` + ``flush``，**不提交**（提交点是 ``app.db.transaction``）。"""

    db.add(trace)
    await db.flush()
    return trace


async def get_by_id_for_tenant(
    db: AsyncSession, log_id: str, *, tenant_id: str
) -> UsageEvent | None:
    """按 ``id``（对外即 ``log_id``）**且** ``tenant_id`` 取一行；缺失与跨租户都返回 ``None``。"""

    row = await db.get(UsageEvent, log_id)
    if row is None or row.tenant_id != tenant_id:
        return None
    return row


async def get_by_id_for_admin(db: AsyncSession, log_id: str) -> UsageEvent | None:
    """管理员只读按 ``log_id`` 取一行（不限租户，仅允许管理员门禁端点调用）。"""

    return await db.get(UsageEvent, log_id)


async def get_by_trace_id_for_tenant(
    db: AsyncSession, trace_id: str, *, tenant_id: str
) -> UsageEvent | None:
    """按 ``trace_id`` 且 ``tenant_id`` 取一行（#106 的反查）。"""

    statement = select(UsageEvent).where(
        UsageEvent.trace_id == trace_id, UsageEvent.tenant_id == tenant_id
    )
    return (await db.execute(statement)).scalar_one_or_none()


async def list_recent_for_tenant(
    db: AsyncSession, *, tenant_id: str, limit: int = 20
) -> list[UsageEvent]:
    """按时间倒序取本租户最近若干条归属索引（排除 ``endpoint = 'index'``，保留 ``NULL``）。"""

    statement = (
        select(UsageEvent)
        .where(
            UsageEvent.tenant_id == tenant_id,
            _excludes_index_endpoint(),
        )
        .order_by(UsageEvent.created_at.desc())
        .limit(limit)
    )
    return list((await db.execute(statement)).scalars().all())


def _apply_filters(
    statement: Select[Any],
    db: AsyncSession,
    *,
    tenant_id: str | None,
    filters: TraceSearchFilter,
) -> Select[Any]:
    conditions: list[ColumnElement[bool]] = [_excludes_index_endpoint()]
    if tenant_id is not None:
        conditions.append(UsageEvent.tenant_id == tenant_id)

    keyword = (filters.q or "").strip()
    if keyword:
        escaped = _escape_like(keyword.lower())
        prefix_pattern = f"{escaped}%"
        contains_pattern = f"%{escaped}%"
        conditions.append(
            or_(
                func.lower(UsageEvent.trace_id).like(prefix_pattern, escape="\\"),
                func.lower(UsageEvent.id).like(prefix_pattern, escape="\\"),
                func.lower(RetrievalFeedback.comment).like(contains_pattern, escape="\\"),
            )
        )

    endpoint = (filters.endpoint or "").strip().lower()
    if endpoint and endpoint != "all" and endpoint in ALLOWED_ENDPOINTS:
        conditions.append(UsageEvent.endpoint == endpoint)

    outcome = (filters.outcome or "").strip().lower()
    if outcome == "ok":
        conditions.append(and_(~_error_expr(), ~_degraded_expr(), ~_empty_expr()))
    elif outcome == "error":
        conditions.append(_error_expr())
    elif outcome == "degraded":
        conditions.append(_degraded_expr())
    elif outcome == "empty":
        conditions.append(_empty_expr())
    elif outcome == "abnormal":
        conditions.append(_abnormal_expr())

    if filters.code is not None:
        conditions.append(UsageEvent.code == filters.code)

    kb_id = (filters.kb_id or "").strip()
    if kb_id:
        conditions.append(_kb_id_condition(db, kb_id))

    key_id = (filters.key_id or "").strip()
    if key_id:
        conditions.append(UsageEvent.key_id == key_id)

    rating = (filters.rating or "").strip().lower()
    if rating == "rated":
        conditions.append(RetrievalFeedback.score.is_not(None))
    elif rating == "unrated":
        conditions.append(RetrievalFeedback.score.is_(None))
    elif rating == "low":
        conditions.append(RetrievalFeedback.score.in_([1, 2]))
    elif rating in {"1", "2", "3", "4", "5"}:
        conditions.append(RetrievalFeedback.score == int(rating))

    if filters.since is not None:
        conditions.append(UsageEvent.created_at >= filters.since)
    if filters.until is not None:
        conditions.append(UsageEvent.created_at <= filters.until)
    if filters.min_latency_ms is not None:
        conditions.append(UsageEvent.latency_ms >= filters.min_latency_ms)

    return statement.where(*conditions)


def _join_feedback(statement: Select[Any], *, tenant_id: str | None) -> Select[Any]:
    join_cond: ColumnElement[bool] = RetrievalFeedback.log_id == UsageEvent.id
    if tenant_id is not None:
        join_cond = and_(join_cond, RetrievalFeedback.tenant_id == tenant_id)
    return statement.outerjoin(RetrievalFeedback, join_cond)


def _order_by_clauses(sort: str) -> tuple[Any, ...]:
    if sort == "latency_desc":
        return (UsageEvent.latency_ms.desc(), UsageEvent.created_at.desc(), UsageEvent.id.desc())
    if sort == "score_asc":
        unrated_last = case((RetrievalFeedback.score.is_(None), 1), else_=0).asc()
        return (
            unrated_last,
            RetrievalFeedback.score.asc(),
            UsageEvent.created_at.desc(),
            UsageEvent.id.desc(),
        )
    return (UsageEvent.created_at.desc(), UsageEvent.id.desc())


async def _search(
    db: AsyncSession,
    *,
    tenant_id: str | None,
    filters: TraceSearchFilter,
) -> TraceSearchPage:
    summary_stmt = _apply_filters(
        _join_feedback(
            select(
                func.count(UsageEvent.id).label("total"),
                func.coalesce(func.sum(case((_abnormal_expr(), 1), else_=0)), 0).label(
                    "abnormal_count"
                ),
                func.count(RetrievalFeedback.score).label("rated_count"),
                func.avg(UsageEvent.latency_ms).label("avg_latency_ms"),
            ).select_from(UsageEvent),
            tenant_id=tenant_id,
        ),
        db,
        tenant_id=tenant_id,
        filters=filters,
    )
    summary_row = (await db.execute(summary_stmt)).one()._mapping
    total = int(summary_row["total"] or 0)
    abnormal_count = int(summary_row["abnormal_count"] or 0)
    rated_count = int(summary_row["rated_count"] or 0)
    avg_raw = summary_row["avg_latency_ms"]
    avg_latency_ms = round(float(avg_raw)) if avg_raw is not None else None
    summary = TraceSearchSummary(
        total=total,
        abnormal_count=abnormal_count,
        rated_count=rated_count,
        avg_latency_ms=avg_latency_ms,
    )

    if total == 0:
        return TraceSearchPage(
            rows=[],
            total=0,
            page=filters.page,
            page_size=filters.page_size,
            summary=summary,
        )

    offset = (filters.page - 1) * filters.page_size
    rows_stmt = (
        _apply_filters(
            _join_feedback(
                select(
                    UsageEvent,
                    RetrievalFeedback.score,
                    RetrievalFeedback.comment,
                ).select_from(UsageEvent),
                tenant_id=tenant_id,
            ),
            db,
            tenant_id=tenant_id,
            filters=filters,
        )
        .order_by(*_order_by_clauses(filters.sort))
        .offset(offset)
        .limit(filters.page_size)
    )
    result_rows = (await db.execute(rows_stmt)).all()
    rows = [
        TraceSearchRow(event=event, score=score, comment=comment)
        for event, score, comment in result_rows
    ]
    return TraceSearchPage(
        rows=rows,
        total=total,
        page=filters.page,
        page_size=filters.page_size,
        summary=summary,
    )


async def search_for_tenant(
    db: AsyncSession,
    *,
    tenant_id: str,
    filters: TraceSearchFilter,
) -> TraceSearchPage:
    """租户视角的多维搜索与真分页（强制租户隔离）。"""

    return await _search(db, tenant_id=tenant_id, filters=filters)


async def search_for_admin(
    db: AsyncSession,
    *,
    tenant_id: str | None = None,
    filters: TraceSearchFilter,
) -> TraceSearchPage:
    """管理员只读全站检索记录搜索（可选按 ``tenant_id`` 筛选）。"""

    normalized_tenant = tenant_id.strip() if tenant_id else None
    return await _search(
        db,
        tenant_id=normalized_tenant or None,
        filters=filters,
    )


async def resolve_key_labels(
    db: AsyncSession,
    key_ids: Iterable[str],
    *,
    tenant_id: str | None = None,
) -> dict[str, str | None]:
    unique_ids = sorted({item for item in key_ids if item})
    if not unique_ids:
        return {}
    stmt = select(ApiKey.id, ApiKey.label).where(ApiKey.id.in_(unique_ids))
    if tenant_id is not None:
        stmt = stmt.where(ApiKey.tenant_id == tenant_id)
    return {row_id: label for row_id, label in (await db.execute(stmt)).all()}


async def resolve_kb_names(
    db: AsyncSession,
    kb_ids: Iterable[str],
    *,
    tenant_id: str | None = None,
) -> dict[str, str]:
    unique_ids = sorted({item for item in kb_ids if item})
    if not unique_ids:
        return {}
    stmt = select(KnowledgeBase.id, KnowledgeBase.name).where(KnowledgeBase.id.in_(unique_ids))
    if tenant_id is not None:
        stmt = stmt.where(KnowledgeBase.tenant_id == tenant_id)
    return {row_id: name for row_id, name in (await db.execute(stmt)).all()}


async def resolve_tenant_names(
    db: AsyncSession,
    tenant_ids: Iterable[str],
) -> dict[str, str]:
    unique_ids = sorted({item for item in tenant_ids if item})
    if not unique_ids:
        return {}
    stmt = select(Tenant.id, Tenant.name).where(Tenant.id.in_(unique_ids))
    return {row_id: name for row_id, name in (await db.execute(stmt)).all()}
