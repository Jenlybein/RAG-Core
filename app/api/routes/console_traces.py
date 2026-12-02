"""控制面检索记录与瀑布接口（租户 ``/console/retrieval-traces/...`` + 管理员 ``/console/admin/retrieval-traces/...``）。

两条门禁边界：
- 租户端走 ``require_console_tenant``（管理员无租户，一律 ``20011``）；租户身份只来自会话；
- 管理员端走 ``get_console_admin``（普通租户账号一律 ``20011``）；全站只读，可按 ``tenant_id`` 筛选与看瀑布。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.console_deps import (
    get_console_admin,
    get_langfuse_reader,
    require_console_tenant,
    tenant_id_of,
)
from app.core.config import settings
from app.core.console_auth import ConsoleIdentity
from app.db.async_session import get_async_db
from app.repositories import retrieval_trace_repository
from app.repositories.retrieval_trace_repository import TraceSearchFilter, TraceSearchRow
from app.schemas.common import ApiResponse, ok
from app.schemas.console_traces import (
    AdminTraceListData,
    AdminTraceListItemData,
    RetrievalWaterfallData,
    TraceListData,
    TraceListItemData,
    TraceSummaryData,
    waterfall_data,
)
from app.services.retrieval_waterfall import (
    RemoteStageReader,
    admin_waterfall_of,
    waterfall_of,
)

router = APIRouter(prefix="/console", tags=["console"])
admin_router = APIRouter(prefix="/console/admin", tags=["console"])

#: ``trace_id`` 的合法形状（32 位十六进制）。校验它不是洁癖：它决定「查不查库」。
_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")

EndpointFilter = Literal["all", "retrieve", "rewrite", "decompose", "research"]
OutcomeFilter = Literal["all", "ok", "error", "degraded", "empty", "abnormal"]
RatingFilter = Literal["all", "rated", "unrated", "low", "1", "2", "3", "4", "5"]
SortOption = Literal["created_desc", "latency_desc", "score_asc"]


def _to_utc_naive(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    if moment.tzinfo is not None:
        return moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


def _iso_utc(moment: datetime | None) -> str | None:
    """格式化为带 ``Z`` 后缀的 UTC ISO-8601 字符串，供前端按浏览器本地时区渲染。"""

    if moment is None:
        return None
    utc_naive = _to_utc_naive(moment)
    assert utc_naive is not None
    return f"{utc_naive.isoformat()}Z"


def _effective_page_size(page_size: int | None, limit: int | None) -> int:
    if page_size is not None:
        return page_size
    if limit is not None:
        return limit
    return 20


def _int_dict(raw: dict[str, object] | None) -> dict[str, int]:
    if not raw:
        return {}
    result: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, int) and not isinstance(value, bool):
            result[str(key)] = value
    return result


def _item_kwargs(
    entry: TraceSearchRow,
    *,
    key_labels: dict[str, str | None],
    kb_names_map: dict[str, str],
) -> dict[str, object]:
    event = entry.event
    kb_ids = [str(item) for item in (event.kb_ids or [])]
    kb_names = [kb_names_map.get(kb_id, kb_id) for kb_id in kb_ids]
    chunk_ids = event.chunk_ids or []
    return {
        "log_id": event.id,
        "trace_id": event.trace_id,
        "created_at": _iso_utc(event.created_at),
        "endpoint": event.endpoint,
        "code": event.code,
        "key_id": event.key_id,
        "key_label": key_labels.get(event.key_id) if event.key_id else None,
        "kb_ids": kb_ids,
        "kb_names": kb_names,
        "kb_count": len(kb_ids),
        "top_k": event.top_k,
        "hit_count": len(chunk_ids),
        "latency_ms": event.latency_ms,
        "degraded_reason": event.degraded_reason,
        "empty_reason": event.empty_reason,
        "score": entry.score,
        "comment": entry.comment,
        "doc_versions": _int_dict(event.doc_versions),
        "index_generations": _int_dict(event.index_generations),
        "meter_r": int(event.meter_r or 0),
        "meter_rr": int(event.meter_rr or 0),
        "meter_llm": int(event.meter_llm or 0),
    }


def _collect_reference_ids(rows: list[TraceSearchRow]) -> tuple[list[str], list[str], list[str]]:
    key_ids: list[str] = []
    kb_ids: list[str] = []
    tenant_ids: list[str] = []
    for entry in rows:
        event = entry.event
        if event.key_id:
            key_ids.append(event.key_id)
        for kb_id in event.kb_ids or []:
            kb_ids.append(str(kb_id))
        if event.tenant_id:
            tenant_ids.append(event.tenant_id)
    return key_ids, kb_ids, tenant_ids


@router.get(
    "/retrieval-traces/{log_id}/waterfall",
    response_model=ApiResponse[RetrievalWaterfallData],
    summary="按 log_id 读回一次检索的六段瀑布（先本地记录、后观测服务）",
)
async def retrieval_waterfall(
    log_id: str = Path(..., min_length=1, description="归属索引的行 id，即 log_id"),
    identity: ConsoleIdentity = Depends(require_console_tenant),
    remote_reader: RemoteStageReader = Depends(get_langfuse_reader),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[RetrievalWaterfallData]:
    waterfall = await waterfall_of(
        db,
        log_id=log_id,
        tenant_id=tenant_id_of(identity),
        remote_reader=remote_reader,
    )
    return ok(waterfall_data(waterfall))


@router.get(
    "/retrieval-traces",
    response_model=ApiResponse[dict],
    summary="按 trace_id 反查 log_id（控制面，只读）",
)
async def retrieval_trace_by_trace_id(
    trace_id: str = Query(..., min_length=1, description="检索响应 metadata.trace_id"),
    identity: ConsoleIdentity = Depends(require_console_tenant),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[dict]:
    normalized = trace_id.strip().lower()
    if not _TRACE_ID.fullmatch(normalized):
        return ok({"log_id": None, "trace_id": normalized})

    row = await retrieval_trace_repository.get_by_trace_id_for_tenant(
        db, normalized, tenant_id=tenant_id_of(identity)
    )
    return ok({"log_id": row.id if row else None, "trace_id": normalized})


@router.get(
    "/retrieval-traces/recent",
    response_model=ApiResponse[TraceListData],
    summary="租户检索记录全功能搜索（多维筛选 / 排序 / 真分页 / 命中集汇总）",
)
async def recent_usage_events(
    q: str | None = Query(None, description="匹配 trace_id 前缀、log_id 前缀或评分备注"),
    endpoint: EndpointFilter | None = Query(None, description="调用能力筛选"),
    outcome: OutcomeFilter | None = Query(None, description="结局筛选"),
    code: int | None = Query(None, description="精确业务错误码"),
    kb_id: str | None = Query(None, description="包含指定知识库 ID"),
    key_id: str | None = Query(None, description="按 API Key ID 筛选"),
    rating: RatingFilter | None = Query(None, description="按评分筛选"),
    since: datetime | None = Query(None, description="起始时间（ISO UTC）"),
    until: datetime | None = Query(None, description="结束时间（ISO UTC）"),
    min_latency_ms: int | None = Query(None, ge=0, description="慢查询最小耗时（ms）"),
    sort: SortOption = Query("created_desc", description="排序方式"),
    page: int = Query(1, ge=1, description="页码（从 1 开始）"),
    page_size: int | None = Query(None, ge=1, le=100, description="每页条数（默认 20，最大 100）"),
    limit: int | None = Query(None, ge=1, le=100, description="向后兼容的条数上限"),
    identity: ConsoleIdentity = Depends(require_console_tenant),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[TraceListData]:
    tenant_id = tenant_id_of(identity)
    effective_size = _effective_page_size(page_size, limit)
    filters = TraceSearchFilter(
        q=q,
        endpoint=endpoint,
        outcome=outcome,
        code=code,
        kb_id=kb_id,
        key_id=key_id,
        rating=rating,
        since=_to_utc_naive(since),
        until=_to_utc_naive(until),
        min_latency_ms=min_latency_ms,
        sort=sort,
        page=page,
        page_size=effective_size,
    )
    result = await retrieval_trace_repository.search_for_tenant(
        db, tenant_id=tenant_id, filters=filters
    )
    key_ids, kb_ids, _ = _collect_reference_ids(result.rows)
    key_labels = await retrieval_trace_repository.resolve_key_labels(
        db, key_ids, tenant_id=tenant_id
    )
    kb_names = await retrieval_trace_repository.resolve_kb_names(db, kb_ids, tenant_id=tenant_id)

    items = [
        TraceListItemData(
            **_item_kwargs(entry, key_labels=key_labels, kb_names_map=kb_names)  # type: ignore[arg-type]
        )
        for entry in result.rows
    ]
    return ok(
        TraceListData(
            items=items,
            total=result.total,
            page=result.page,
            page_size=result.page_size,
            limit=result.page_size,
            summary=TraceSummaryData(
                total=result.summary.total,
                abnormal_count=result.summary.abnormal_count,
                rated_count=result.summary.rated_count,
                avg_latency_ms=result.summary.avg_latency_ms,
            ),
        )
    )


@admin_router.get(
    "/retrieval-traces/recent",
    response_model=ApiResponse[AdminTraceListData],
    summary="管理员全站检索记录搜索（跨租户只读，支持按租户及全部维度筛选）",
)
async def admin_recent_usage_events(
    tenant_id: str | None = Query(None, description="按租户 ID 筛选"),
    q: str | None = Query(None, description="匹配 trace_id 前缀、log_id 前缀或评分备注"),
    endpoint: EndpointFilter | None = Query(None, description="调用能力筛选"),
    outcome: OutcomeFilter | None = Query(None, description="结局筛选"),
    code: int | None = Query(None, description="精确业务错误码"),
    kb_id: str | None = Query(None, description="包含指定知识库 ID"),
    key_id: str | None = Query(None, description="按 API Key ID 筛选"),
    rating: RatingFilter | None = Query(None, description="按评分筛选"),
    since: datetime | None = Query(None, description="起始时间（ISO UTC）"),
    until: datetime | None = Query(None, description="结束时间（ISO UTC）"),
    min_latency_ms: int | None = Query(None, ge=0, description="慢查询最小耗时（ms）"),
    sort: SortOption = Query("created_desc", description="排序方式"),
    page: int = Query(1, ge=1, description="页码（从 1 开始）"),
    page_size: int | None = Query(None, ge=1, le=100, description="每页条数（默认 20，最大 100）"),
    limit: int | None = Query(None, ge=1, le=100, description="向后兼容的条数上限"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[AdminTraceListData]:
    effective_size = _effective_page_size(page_size, limit)
    filters = TraceSearchFilter(
        q=q,
        endpoint=endpoint,
        outcome=outcome,
        code=code,
        kb_id=kb_id,
        key_id=key_id,
        rating=rating,
        since=_to_utc_naive(since),
        until=_to_utc_naive(until),
        min_latency_ms=min_latency_ms,
        sort=sort,
        page=page,
        page_size=effective_size,
    )
    result = await retrieval_trace_repository.search_for_admin(
        db, tenant_id=tenant_id, filters=filters
    )
    key_ids, kb_ids, tenant_ids = _collect_reference_ids(result.rows)
    key_labels = await retrieval_trace_repository.resolve_key_labels(db, key_ids)
    kb_names = await retrieval_trace_repository.resolve_kb_names(db, kb_ids)
    tenant_names = await retrieval_trace_repository.resolve_tenant_names(db, tenant_ids)

    items = [
        AdminTraceListItemData(
            **_item_kwargs(entry, key_labels=key_labels, kb_names_map=kb_names),  # type: ignore[arg-type]
            tenant_id=entry.event.tenant_id,
            tenant_name=tenant_names.get(entry.event.tenant_id),
        )
        for entry in result.rows
    ]
    return ok(
        AdminTraceListData(
            items=items,
            total=result.total,
            page=result.page,
            page_size=result.page_size,
            limit=result.page_size,
            summary=TraceSummaryData(
                total=result.summary.total,
                abnormal_count=result.summary.abnormal_count,
                rated_count=result.summary.rated_count,
                avg_latency_ms=result.summary.avg_latency_ms,
            ),
        )
    )


@admin_router.get(
    "/retrieval-traces/{log_id}/waterfall",
    response_model=ApiResponse[RetrievalWaterfallData],
    summary="管理员按 log_id 读回任意租户一次检索的六段瀑布（只读）",
)
async def admin_retrieval_waterfall(
    log_id: str = Path(..., min_length=1, description="归属索引的行 id，即 log_id"),
    identity: ConsoleIdentity = Depends(get_console_admin),
    remote_reader: RemoteStageReader = Depends(get_langfuse_reader),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[RetrievalWaterfallData]:
    waterfall = await admin_waterfall_of(
        db,
        log_id=log_id,
        remote_reader=remote_reader,
    )
    return ok(waterfall_data(waterfall))


@router.get(
    "/runtime-info",
    response_model=ApiResponse[dict],
    summary="控制台需要知道的运行时事实（观测去向 / 观测栈地址 / 鉴权是否开启）",
)
def runtime_info(
    identity: ConsoleIdentity = Depends(require_console_tenant),
) -> ApiResponse[dict]:
    sink = settings.TRACE_SINK
    host = (settings.LANGFUSE_PUBLIC_URL or settings.LANGFUSE_HOST).rstrip("/")
    return ok(
        {
            "trace_sink": sink,
            "langfuse_host": host if (sink == "langfuse" and host) else None,
            "auth_enabled": settings.AUTH_ENABLED,
        }
    )
