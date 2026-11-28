"""投递缝：``enqueue_document`` 的 ``queue`` 与「批量重建走 build 队列」的部署契约。

## 为什么这两条值得单独钉住

ADR-0034 决策八把「删掉并发名额」的唯一缓解写成「构建走专用队列 + 专用 worker」。
第 17 步现场九删掉了整库构建那层记账，但**隔离本身要留着**：批量重建（一次点「全库重建」
或改切块设置）投的逐篇任务走 ``build`` 队列，上传与单篇重建仍走默认队列。

三处各写一遍队列名（`console_kb_service.REBUILD_QUEUE` / `deploy/docker-compose.yml` 的
``-Q build`` / `celery_app` 的说明），任何一处改名都不会有测试变红——症状是部署侧那个
``worker-build`` 容器消费不到任何消息（重建任务堆在 broker 里不动），而接口一切正常。
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from app.services import console_kb_service, index_dispatch


def test_the_default_queue_is_the_original_call_shape(
    _offline_dispatch: tuple[list[dict[str, Any]], list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``queue=None`` 时 ``apply_async`` 的调用**与改造前逐字一致**（连关键字都不出现）。

    为什么较真：多带一个 ``queue=None`` 关键字不会影响 Celery 路由，但会让「默认队列」
    变成「显式指定了一个叫 None 的队列」——它出现在每一个上传请求的投递路径上，是本步
    最容易顺手改坏、又最不容易被发现的一处。
    """

    seen: list[dict[str, Any]] = []

    class _Publisher:
        def apply_async(self, **kwargs: Any) -> None:
            seen.append(kwargs)

    # 注入点就是 `get_task_publisher()`：conftest 的 autouse 夹具已经把**默认**发布器换成
    # 记账版，这里再换一层，好让「调用形状」（有没有 queue 关键字）本身成为可断言的事实。
    monkeypatch.setattr(index_dispatch, "get_task_publisher", lambda: _Publisher())

    index_dispatch.enqueue_document(
        document_id="doc-1", tenant_id="tenant-a", kb_id="kb-1", request_id=None
    )

    assert seen == [
        {
            "kwargs": {
                "document_id": "doc-1",
                "tenant_id": "tenant-a",
                "kb_id": "kb-1",
                "request_id": None,
                "reparse": False,
                "doc_version": None,
            },
            "task_id": "doc:doc-1",
        }
    ], seen
    assert "queue" not in seen[0], "默认队列不许出现 queue 关键字"


def test_a_named_queue_reaches_apply_async(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非空 ``queue`` 要原样传到 ``apply_async``：``build`` 隔离靠这一步落地。"""

    seen: list[dict[str, Any]] = []

    class _Publisher:
        def apply_async(self, **kwargs: Any) -> None:
            seen.append(kwargs)

    monkeypatch.setattr(index_dispatch, "get_task_publisher", lambda: _Publisher())

    index_dispatch.enqueue_document(
        document_id="doc-1",
        tenant_id="tenant-a",
        kb_id="kb-1",
        request_id="req-1",
        queue=console_kb_service.REBUILD_QUEUE,
    )

    assert seen[0]["queue"] == "build"
    assert seen[0]["kwargs"]["request_id"] == "req-1", "载荷本身不受换队列影响"


def test_the_rebuild_queue_name_matches_the_deployment() -> None:
    """``REBUILD_QUEUE`` 必须与 compose 里 ``worker-build`` 消费的队列同名（字面量钉住）。

    这条用例的意义是「改名会红」。改成读 compose 文件而不是抄一个常量：抄常量等于把
    同一个事实写三遍，而其中两遍永远不会被验证。
    """

    from pathlib import Path

    compose = (Path(__file__).resolve().parent.parent / "deploy" / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    # compose 里是 YAML 列表形式（``"-Q",`` 换行 ``"build",``），所以按「两个相邻项」判。
    assert re.search(
        r'"-Q",\s*"{}"'.format(re.escape(console_kb_service.REBUILD_QUEUE)), compose
    ), "部署侧的 worker-build 消费队列必须与 REBUILD_QUEUE 一致，否则重建任务没人消费"
