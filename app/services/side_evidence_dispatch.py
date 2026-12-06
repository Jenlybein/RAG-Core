"""语义旁证跑批的原生异步 Hatchet 投递缝（#293 / #294）。

任务模块在首次派发时惰性导入，路由层不依赖 Worker 任务模块；离线测试套通过
:func:`set_side_evidence_publisher` 注入异步记账发布器。
"""

from __future__ import annotations

from app.services.index_dispatch import (
    AsyncTaskPublisher,
    HatchetTaskPublisher,
    PublisherSlot,
)


def _side_evidence_task_publisher() -> AsyncTaskPublisher:
    from app.tasks.side_evidence import run_side_evidence_task

    return HatchetTaskPublisher(run_side_evidence_task)


#: 语义旁证任务的发布器槽。
_side_evidence_slot: PublisherSlot[AsyncTaskPublisher] = PublisherSlot(
    _side_evidence_task_publisher, name="side-evidence"
)


def set_side_evidence_publisher(publisher: AsyncTaskPublisher | None) -> None:
    """注入旁证任务的发布器（离线套件设为异步记账替身；``None`` 复原生产实现）。"""

    _side_evidence_slot.set(publisher)


def get_side_evidence_publisher() -> AsyncTaskPublisher:
    """取旁证任务当前生效的发布器。"""

    return _side_evidence_slot.current()


def side_evidence_publisher_is_injected() -> bool:
    """旁证投递缝是否处于替身注入状态。"""

    return _side_evidence_slot.is_injected()


async def enqueue_side_evidence(
    *,
    run_id: str,
    out_dir: str | None = None,
    limit: int | None = None,
    tenant_id: str | None = None,
    dataset_id: str | None = None,
    query_variant: str | None = None,
    endpoints: list[str] | None = None,
) -> str | None:
    """原生异步投递一次 RAGAS 语义评测跑批任务，返回 Hatchet workflow run ID。"""

    payload: dict[str, object] = {
        "run_id": run_id,
        "out_dir": out_dir,
        "limit": limit,
        "tenant_id": tenant_id,
    }
    if dataset_id:
        payload["dataset_id"] = dataset_id
    if query_variant:
        payload["query_variant"] = query_variant
    if endpoints:
        payload["endpoints"] = list(endpoints)
    return await get_side_evidence_publisher().aio_dispatch(payload)


__all__ = [
    "enqueue_side_evidence",
    "get_side_evidence_publisher",
    "set_side_evidence_publisher",
    "side_evidence_publisher_is_injected",
]
