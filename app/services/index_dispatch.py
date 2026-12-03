"""原生异步任务分发契约与文档索引投递缝（#293 / #294）。

本模块统一定义三条后台任务投递缝共享的异步分发协议、优先级枚举、发布器槽（``PublisherSlot``）
与 Hatchet 生产适配器，并彻底移除旧 Celery 时代的 ``apply_async``、``queue`` 队列路由与
``asyncio.to_thread`` 同步桥接包装：

* **优先级取代双队列**：日常上传、文档更新与单篇重建以 :attr:`DispatchPriority.HIGH` 派发，
  全库批量重建与清扫器重投以 :attr:`DispatchPriority.LOW` 派发；底层由单一 Hatchet Worker
  按 ``input.tenant_id`` 做 ``GROUP_ROUND_ROBIN`` 公平调度。
* **可注入的异步发布器槽**：离线测试套在 ``tests/conftest.py`` 中向三条槽统一注入
  异步记账发布器，载荷组装与优先级映射仍走真实代码，但不碰任何外部引擎。
* **任务模块惰性导入**：生产适配器在首次触发时才导入 ``app.tasks.*``，避免 API 路由层
  与控制面服务对 Worker 任务模块产生导入期强耦合。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import Enum
from typing import Any, Generic, Protocol, TypeVar, cast

from hatchet_sdk import Priority, Standalone

from app import hatchet_app


class DispatchPriority(str, Enum):
    """后台任务调度优先级（取代旧的常规队列 / build 队列分流）。"""

    HIGH = "HIGH"
    LOW = "LOW"

    def to_hatchet(self) -> Priority:
        """转换为 hatchet-sdk 2.x 接受的 ``Priority`` 字面量。"""

        return cast(Priority, self.value)


class AsyncTaskPublisher(Protocol):
    """统一原生异步任务发布协议；返回 Hatchet workflow run ID（或 ``None``）。"""

    async def aio_dispatch(
        self,
        payload: Mapping[str, Any],
        *,
        priority: DispatchPriority | None = None,
    ) -> str | None: ...


class AsyncCancellableTaskPublisher(AsyncTaskPublisher, Protocol):
    """支持原生异步取消的发布协议（用于阶梯评测任务的精准取消）。"""

    async def aio_cancel(self, run_id: str) -> None: ...


TPublisher = TypeVar("TPublisher", bound=AsyncTaskPublisher)


class PublisherSlot(Generic[TPublisher]):
    """可注入的异步发布器槽：未注入时惰性构造生产 Hatchet 适配器。"""

    def __init__(self, factory: Callable[[], TPublisher], *, name: str) -> None:
        self._factory = factory
        self._name = name
        self._injected: TPublisher | None = None

    @property
    def name(self) -> str:
        return self._name

    def set(self, publisher: TPublisher | None) -> None:
        """注入发布器（离线测试注入异步记账替身；``None`` 复原生产实现）。"""

        self._injected = publisher

    def current(self) -> TPublisher:
        """取当前生效的发布器：注入替身优先，否则按需构造生产实现。"""

        if self._injected is not None:
            return self._injected
        return self._factory()

    def is_injected(self) -> bool:
        """是否处于离线替身注入状态——测试自检用，不直接触碰私有字段。"""

        return self._injected is not None


class HatchetTaskPublisher:
    """将 Hatchet ``Standalone`` 任务包装为 :class:`AsyncTaskPublisher`。

    通过 ``task.input_validator.validate_python(...)`` 校验入参，既确保类型契约在投递边界
    生效，又避免直接向 Pydantic TypeAdapter 传裸 dict 触发序列化警告。
    """

    def __init__(self, task: Standalone[Any, Any]) -> None:
        self._task = task

    async def aio_dispatch(
        self,
        payload: Mapping[str, Any],
        *,
        priority: DispatchPriority | None = None,
    ) -> str | None:
        raw_payload = dict(payload)
        validator = getattr(self._task, "input_validator", None)
        task_input: Any = (
            validator.validate_python(raw_payload) if validator is not None else raw_payload
        )
        run_ref = await self._task.aio_run(
            task_input,
            wait_for_result=False,
            priority=priority.to_hatchet() if priority is not None else None,
        )
        run_id = getattr(run_ref, "workflow_run_id", None)
        return str(run_id) if run_id is not None else None


class HatchetCancellableTaskPublisher(HatchetTaskPublisher):
    """在 :class:`HatchetTaskPublisher` 基础上暴露 Hatchet 原生异步取消能力。"""

    async def aio_cancel(self, run_id: str) -> None:
        await hatchet_app.get_hatchet().runs.aio_cancel(run_id)


def _index_task_publisher() -> AsyncTaskPublisher:
    from app.tasks.indexing import index_document_task

    return HatchetTaskPublisher(index_document_task)


#: 文档索引任务的发布器槽。离线套件通过 :func:`set_task_publisher` 注入异步记账替身。
_index_slot: PublisherSlot[AsyncTaskPublisher] = PublisherSlot(
    _index_task_publisher, name="index"
)


def set_task_publisher(publisher: AsyncTaskPublisher | None) -> None:
    """注入文档索引任务的发布器（``None`` 复原生产 Hatchet 实现）。"""

    _index_slot.set(publisher)


def get_task_publisher() -> AsyncTaskPublisher:
    """取文档索引任务当前生效的发布器。"""

    return _index_slot.current()


def index_publisher_is_injected() -> bool:
    """文档索引投递缝是否处于替身注入状态。"""

    return _index_slot.is_injected()


async def enqueue_document(
    *,
    document_id: str,
    tenant_id: str,
    kb_id: str,
    request_id: str | None,
    reparse: bool = False,
    doc_version: int | None = None,
    allow_success: bool = False,
    priority: DispatchPriority = DispatchPriority.HIGH,
) -> str | None:
    """原生异步投递单篇文档索引任务，返回 Hatchet workflow run ID。

    * ``doc_version`` 随载荷显式传递（即使为 ``None``），确保 Worker 索引的是投递时刻锁定的
      目标稿次而非漂移后的活指针；
    * ``priority`` 取代旧的 ``queue`` 参数：上传、文档更新与单篇重建默认走 ``HIGH``，
      全库批量重建与清扫器重投显式传 ``LOW``。
    """

    payload: dict[str, Any] = {
        "document_id": document_id,
        "tenant_id": tenant_id,
        "kb_id": kb_id,
        "request_id": request_id,
        "reparse": reparse,
        "doc_version": doc_version,
        "allow_success": allow_success,
    }
    return await get_task_publisher().aio_dispatch(payload, priority=priority)


__all__ = [
    "AsyncCancellableTaskPublisher",
    "AsyncTaskPublisher",
    "DispatchPriority",
    "HatchetCancellableTaskPublisher",
    "HatchetTaskPublisher",
    "PublisherSlot",
    "enqueue_document",
    "get_task_publisher",
    "index_publisher_is_injected",
    "set_task_publisher",
]
