"""评测跑批的 Celery 投递缝（#231）：与旁证任务同型，支持离线注入假发布器。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from app.services.index_dispatch import PublisherSlot, TaskPublisher


def _eval_task() -> TaskPublisher:
    from app.tasks.eval_tasks import run_eval_task

    return run_eval_task


#: 评测子系统任务的发布器槽。
_eval_slot = PublisherSlot(_eval_task, name="eval-run")


def set_eval_publisher(publisher: TaskPublisher | None) -> None:
    """注入评测任务的发布器（离线单测设为记账版；``None`` 复原生产实现）。"""

    _eval_slot.set(publisher)


def eval_publisher_is_injected() -> bool:
    """评测投递缝是否处于注入状态。"""

    return _eval_slot.is_injected()


def enqueue_eval_run(*, run_id: str, resume: bool = False) -> None:
    """把一次单阶段或阶梯评测投递给 Worker。"""

    kwargs: dict[str, object] = {"run_id": run_id}
    if resume:
        kwargs["resume"] = True
    _eval_slot.current().apply_async(
        kwargs=kwargs,
        task_id=f"eval:{run_id}",
    )


def revoke_eval_run(*, run_id: str) -> None:
    """向 Celery 发送撤销信号，中断排队中或运行中的评测任务。"""

    if _eval_slot.is_injected():
        return
    try:
        from app.celery_app import celery_app

        celery_app.control.revoke(f"eval:{run_id}", terminate=True)
    except Exception:  # noqa: BLE001
        pass


async def enqueue_eval_run_after_commit(
    *,
    publish: Callable[..., Any],
    run_id: str,
    resume: bool = False,
) -> None:
    """``after_commit`` 用的异步版本：将阻塞的 Celery Broker 写入移交线程池，避免占住事件循环。"""

    kwargs: dict[str, Any] = {"run_id": run_id}
    if resume:
        kwargs["resume"] = True
    await asyncio.to_thread(publish, **kwargs)


async def revoke_eval_run_after_commit(
    *,
    revoke: Callable[..., Any],
    run_id: str,
) -> None:
    """``after_commit`` 用的异步版本：将阻塞的 Celery 撤销信号移交线程池，避免占住事件循环。"""

    await asyncio.to_thread(revoke, run_id=run_id)
