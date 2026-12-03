"""阶梯评测跑批的原生异步 Hatchet 投递与取消缝（#293 / #294）。"""

from __future__ import annotations

from app.services.index_dispatch import (
    AsyncCancellableTaskPublisher,
    HatchetCancellableTaskPublisher,
    PublisherSlot,
)


def _eval_task_publisher() -> AsyncCancellableTaskPublisher:
    from app.tasks.eval_tasks import run_eval_task

    return HatchetCancellableTaskPublisher(run_eval_task)


#: 阶梯评测任务的发布器槽（支持原生异步分发与取消）。
_eval_slot: PublisherSlot[AsyncCancellableTaskPublisher] = PublisherSlot(
    _eval_task_publisher, name="eval-run"
)


def set_eval_publisher(publisher: AsyncCancellableTaskPublisher | None) -> None:
    """注入评测任务的发布器（离线单测设为异步记账替身；``None`` 复原生产实现）。"""

    _eval_slot.set(publisher)


def get_eval_publisher() -> AsyncCancellableTaskPublisher:
    """取评测任务当前生效的发布器。"""

    return _eval_slot.current()


def eval_publisher_is_injected() -> bool:
    """评测投递缝是否处于替身注入状态。"""

    return _eval_slot.is_injected()


async def enqueue_eval_run(*, run_id: str, resume: bool = False) -> str | None:
    """原生异步触发一次单阶段或渐进式阶梯评测，返回 Hatchet workflow run ID。"""

    return await get_eval_publisher().aio_dispatch({"run_id": run_id, "resume": resume})


async def cancel_eval_run(*, hatchet_run_id: str) -> None:
    """按持久化的 ``hatchet_run_id`` 调用 Hatchet 原生异步取消接口中断评测任务。

    空字符串或纯空白直接视为无操作，便于调用方安全处理尚未落库 ``hatchet_run_id`` 的记录。
    """

    cleaned = hatchet_run_id.strip()
    if not cleaned:
        return
    await get_eval_publisher().aio_cancel(cleaned)


__all__ = [
    "cancel_eval_run",
    "enqueue_eval_run",
    "eval_publisher_is_injected",
    "get_eval_publisher",
    "set_eval_publisher",
]
