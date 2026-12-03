"""投递缝：``enqueue_document`` 的原生异步优先级调度契约（#293 / #295）。

快慢优先级取代旧的 ``REBUILD_QUEUE`` 双队列分流：
* 日常文档上传、版本更新与单篇重建默认以 :attr:`DispatchPriority.HIGH` 派发；
* 全库批量重建与落后产物重投以 :attr:`DispatchPriority.LOW` 派发；
* ``console_kb_service`` 与 ``generation_sweep`` 不再保留 ``REBUILD_QUEUE`` 常量。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.services import console_kb_service, generation_sweep, index_dispatch
from app.services.index_dispatch import DispatchPriority, HatchetTaskPublisher
from app.tasks.indexing import IndexDocumentInput, index_document_task


@pytest.mark.asyncio
async def test_enqueue_document_defaults_to_high_priority_with_full_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """缺省优先级为 ``DispatchPriority.HIGH``，且完整载荷字段原样到达发布器。"""

    seen: list[dict[str, Any]] = []

    class _Publisher:
        async def aio_dispatch(
            self,
            payload: dict[str, Any],
            *,
            priority: DispatchPriority | None = None,
        ) -> str:
            seen.append({"payload": dict(payload), "priority": priority})
            return "run-high-1"

    monkeypatch.setattr(index_dispatch, "get_task_publisher", lambda: _Publisher())

    run_id = await index_dispatch.enqueue_document(
        document_id="doc-1",
        tenant_id="tenant-a",
        kb_id="kb-1",
        request_id=None,
    )

    assert run_id == "run-high-1"
    assert seen == [
        {
            "payload": {
                "document_id": "doc-1",
                "tenant_id": "tenant-a",
                "kb_id": "kb-1",
                "request_id": None,
                "reparse": False,
                "doc_version": None,
                "allow_success": False,
            },
            "priority": DispatchPriority.HIGH,
        }
    ]


@pytest.mark.asyncio
async def test_enqueue_document_forwards_low_priority_for_bulk_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全库重建 / 清扫重投显式传入 ``DispatchPriority.LOW`` 时必须原样抵达发布器。"""

    seen: list[dict[str, Any]] = []

    class _Publisher:
        async def aio_dispatch(
            self,
            payload: dict[str, Any],
            *,
            priority: DispatchPriority | None = None,
        ) -> str:
            seen.append({"payload": dict(payload), "priority": priority})
            return "run-low-1"

    monkeypatch.setattr(index_dispatch, "get_task_publisher", lambda: _Publisher())

    run_id = await index_dispatch.enqueue_document(
        document_id="doc-1",
        tenant_id="tenant-a",
        kb_id="kb-1",
        request_id="req-1",
        doc_version=2,
        priority=DispatchPriority.LOW,
    )

    assert run_id == "run-low-1"
    assert seen[0]["priority"] is DispatchPriority.LOW
    assert seen[0]["payload"]["request_id"] == "req-1"
    assert seen[0]["payload"]["doc_version"] == 2


@pytest.mark.asyncio
async def test_hatchet_task_publisher_validates_index_document_input_and_maps_priority(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """生产适配器在触发 ``index_document_task.aio_run`` 时把载荷校验为 ``IndexDocumentInput``。"""

    captured: list[dict[str, Any]] = []

    class _RunRef:
        workflow_run_id = "wf-index-42"

    async def _fake_aio_run(
        task_input: Any,
        *,
        wait_for_result: bool = True,
        priority: Any = None,
    ) -> _RunRef:
        captured.append(
            {
                "input": task_input,
                "wait_for_result": wait_for_result,
                "priority": priority,
            }
        )
        return _RunRef()

    monkeypatch.setattr(index_document_task, "aio_run", _fake_aio_run)
    publisher = HatchetTaskPublisher(index_document_task)

    run_id = await publisher.aio_dispatch(
        {
            "document_id": "doc-42",
            "tenant_id": "tenant-z",
            "kb_id": "kb-9",
            "request_id": "req-42",
            "reparse": True,
            "doc_version": 3,
            "allow_success": True,
        },
        priority=DispatchPriority.LOW,
    )

    assert run_id == "wf-index-42"
    assert len(captured) == 1
    assert isinstance(captured[0]["input"], IndexDocumentInput)
    assert captured[0]["input"].tenant_id == "tenant-z"
    assert captured[0]["input"].doc_version == 3
    assert captured[0]["wait_for_result"] is False
    assert captured[0]["priority"] == "LOW"


def test_rebuild_queue_constants_are_removed() -> None:
    """旧 Celery 构建专用队列常量 ``REBUILD_QUEUE`` 必须彻底删除。"""

    assert not hasattr(console_kb_service, "REBUILD_QUEUE")
    assert not hasattr(generation_sweep, "REBUILD_QUEUE")
