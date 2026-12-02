"""控制面检索记录与瀑布图的响应模型（#103 / #283）。

这里不会出现任何凭据或原始查询文本（ADR-0021）：观测服务的 host 与 key 只留在服务端配置，
列表与详情只返回结构化追踪字段与调用方人工填写的评分备注。
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.services.retrieval_waterfall import RetrievalWaterfall


class StageTimingData(BaseModel):
    """一段：名字与毫秒数。名字取自 ``stage_timing`` 的六段词表。"""

    name: str
    duration_ms: float


class RetrievalWaterfallData(BaseModel):
    """一次检索的瀑布（控制面只读）。"""

    log_id: str
    trace_id: str
    enabled: bool
    source: str | None
    reason: str | None
    note: str | None
    latency_ms: int
    created_at: datetime | None
    stages: list[StageTimingData]


class TraceSummaryData(BaseModel):
    """命中全集的汇总统计（非仅当前页）。"""

    total: int
    abnormal_count: int
    rated_count: int
    avg_latency_ms: int | None


class TraceListItemData(BaseModel):
    """单条检索记录的结构化展示字段（租户视角）。"""

    log_id: str
    trace_id: str
    created_at: str | None
    endpoint: str | None
    code: int | None
    key_id: str | None
    key_label: str | None
    kb_ids: list[str]
    kb_names: list[str]
    kb_count: int
    top_k: int | None
    hit_count: int
    latency_ms: int | None
    degraded_reason: str | None
    empty_reason: str | None
    score: int | None
    comment: str | None
    doc_versions: dict[str, int]
    index_generations: dict[str, int]
    meter_r: int
    meter_rr: int
    meter_llm: int


class AdminTraceListItemData(TraceListItemData):
    """管理员视角的单条检索记录：在租户字段基础上附带租户标识与名称。"""

    tenant_id: str
    tenant_name: str | None


class TraceListData(BaseModel):
    """租户检索记录分页响应（保留 ``limit`` 兼容旧调用方）。"""

    items: list[TraceListItemData]
    total: int
    page: int
    page_size: int
    limit: int
    summary: TraceSummaryData


class AdminTraceListData(BaseModel):
    """管理员全站检索记录分页响应。"""

    items: list[AdminTraceListItemData]
    total: int
    page: int
    page_size: int
    limit: int
    summary: TraceSummaryData


def waterfall_data(waterfall: RetrievalWaterfall) -> RetrievalWaterfallData:
    """服务层结论 → 响应模型（唯一一次转换，字段一一对应，不做二次计算）。"""

    return RetrievalWaterfallData(
        log_id=waterfall.log_id,
        trace_id=waterfall.trace_id,
        enabled=waterfall.enabled,
        source=waterfall.source,
        reason=waterfall.reason,
        note=waterfall.note,
        latency_ms=waterfall.latency_ms,
        created_at=waterfall.created_at,
        stages=[
            StageTimingData(name=stage.name, duration_ms=stage.duration_ms)
            for stage in waterfall.stages
        ],
    )
