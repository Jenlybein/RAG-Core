"""Hatchet 原生异步文档索引任务（#293 / #295）。

单 Worker 原生 ``asyncio`` 进程里运行完整索引流水线，直接复用进程级异步数据库连接池
与共享 HTTP 客户端（两者在 Worker 优雅停机时由 :func:`app.hatchet_app.worker_lifespan`
确定性释放，**任务体里不关共享 HTTP 客户端**，只负责在 ``finally`` 中关闭本次任务的
``AsyncSession``，防止连接停留在 ``idle in transaction``）。

并发与优先级调度：
* 按 ``input.tenant_id`` 绑定 Hatchet 原生 ``GROUP_ROUND_ROBIN`` 并发限流策略，单租户最大
  并发槽位取自 ``settings.TENANT_MAX_CONCURRENT_INDEX``，消除大户批量上传阻塞小户的问题；
* 默认优先级为 ``HIGH``（日常上传、文档更新、单篇重建）；全库批量重建与清扫器重投由
  调用方以 ``DispatchPriority.LOW`` 触发，不再需要独立构建队列或第二套 Worker 容器。

失败分两类：
* **可重试**（``RETRYABLE_ERROR_CODES``：模型超时 / 请求失败 / embedding 失败 /
  系统繁忙，且 ``ctx.retry_count < INDEX_MAX_RETRIES``）→ 先回滚并调用
  ``release_index_claim_async`` 释放租约并提交，再原样抛出异常交由 Hatchet 指数退避重试；
  不释放的话，下一次重试的 CAS 会看到仍然新鲜的租约而静默跳过；
* 其余（解析失败、内容为空、文档不存在、向量数量不一致、容量超限 ``20036`` 等）或次数
  用尽 → ``_mark_failed`` 回写 ``status=2`` + 清空 ``index_claimed_at`` + 脱敏固定文案
  （``20036`` 例外保留中文容量提示）+ 发布 ``document.failed`` SSE 事件，记
  ``document indexing failed`` 堆栈日志，并抛出 :class:`NonRetryableError` 通知 Hatchet
  立即终止重试。
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any, Final

import structlog
from hatchet_sdk import ConcurrencyStrategy, Context, NonRetryableError
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.contextvars import bind_contextvars, clear_contextvars

from app.core.config import settings
from app.core.exceptions import AppError, ErrorCode
from app.db.session_factory import async_session_factory
from app.db.transaction import async_commit_now, async_rollback_now
from app.hatchet_app import hatchet
from app.providers.llm import set_role_resolver
from app.providers.upstream_errors import extract_upstream_error
from app.repositories import document_repository
from app.services import model_config_service, runtime_settings
from app.services.console_events import EVENT_DOCUMENT_FAILED, publish_console_event
from app.services.indexing_service import INDEXING_FAILED_MESSAGE, IndexingService
from app.utils.status import DocumentStatus

logger = structlog.get_logger(__name__)

#: 文档索引任务最大自动重试次数（首次执行为 ``ctx.retry_count == 0``，共最多尝试 3 次）。
INDEX_MAX_RETRIES: Final[int] = 2

# 白名单：只有外部依赖的**瞬时**失败才值得重试。解析失败、内容为空、文档不存在、
# 容量超限这类错误再跑一次也不会变好，重试只是把失败延迟三倍并多烧配额。
RETRYABLE_ERROR_CODES = {
    ErrorCode.API_TIMEOUT,
    ErrorCode.API_REQUEST_ERROR,
    ErrorCode.EMBEDDING_FAILED,
    ErrorCode.SYSTEM_BUSY,
}


class IndexDocumentInput(BaseModel):
    """文档索引任务的强类型入参契约（模块级定义，供 ``@hatchet.task`` 运行期校验）。"""

    document_id: str
    tenant_id: str
    kb_id: str
    request_id: str | None = None
    reparse: bool = False
    doc_version: int | None = None
    allow_success: bool = False


def _is_retryable(exc: BaseException) -> bool:
    """这个异常是否属于「再试一次可能就好」的那一类。

    纯函数，不碰数据库、不碰 Hatchet：任务体的重试决策与测试的真值表都读它。
    """

    if not (isinstance(exc, AppError) and exc.code in RETRYABLE_ERROR_CODES):
        return False
    upstream = extract_upstream_error(exc)
    if upstream is not None and not upstream.retryable:
        return False
    return True


def _failure_message(exc: BaseException | None) -> str:
    """落库的失败文案：默认通用脱敏句，**容量型拒绝（20036）**用后端给的中文（带数字）。

    其余异常的原文里可能有路径、SQL、内部主机名——那是排障信息，属于日志，不属于用户界面。
    而容量型拒绝的 ``message`` 是 ``static_quota`` 里固定写的中文句，天生用于用户展示。
    """

    if isinstance(exc, AppError) and int(exc.code) == int(ErrorCode.KB_TOKEN_QUOTA_EXCEEDED):
        text = str(exc.msg or "").strip()
        if text:
            return text
    return INDEXING_FAILED_MESSAGE


async def _mark_failed(
    db: AsyncSession, document_id: str, exc: BaseException | None = None
) -> None:
    """失败留痕：回滚半成品事务，另起一段写 ``status=2`` + 清租约 + 脱敏/20036 文案 + 推 SSE。

    异常原文只进 ``logger.exception`` 的堆栈，绝不落库（``20036`` 容量中文提示除外）。
    清除租约走语句（``release_index_claim_async``）与状态回写保持一致，确保失败终态不留租约。
    """

    await async_rollback_now(db)
    doc = await document_repository.get_by_id(db, document_id)
    if doc is None:
        return
    written = await document_repository.update_status(
        db, doc, DocumentStatus.FAILED, _failure_message(exc)
    )
    if written != 1:
        logger.warning(
            "failed status write touched no row",
            document_id=document_id,
            tenant_id=doc.tenant_id,
            written=written,
        )
    # 失败终态同样不保留租约：下一次重建 / 重试不能看到一份「新鲜的失败租约」。
    await document_repository.release_index_claim_async(db, document_id, tenant_id=doc.tenant_id)
    await async_commit_now(db)
    await publish_console_event(
        tenant_id=doc.tenant_id,
        event_type=EVENT_DOCUMENT_FAILED,
        kb_id=doc.kb_id,
        document_id=document_id,
        status=int(DocumentStatus.FAILED),
    )


@hatchet.task(
    name="index-document",
    input_validator=IndexDocumentInput,
    concurrency=ConcurrencyStrategy(
        expression="input.tenant_id",
        max_runs=settings.TENANT_MAX_CONCURRENT_INDEX,
        strategy="GROUP_ROUND_ROBIN",
    ),
    retries=INDEX_MAX_RETRIES,
    backoff_factor=2.0,
    backoff_max=timedelta(seconds=60),
    execution_timeout=timedelta(minutes=30),
    schedule_timeout=timedelta(hours=24),
    default_priority="HIGH",
)
async def index_document_task(input: IndexDocumentInput, ctx: Context) -> dict[str, Any]:
    """文档索引 Hatchet 原生异步任务入口（由 ``app/services/index_dispatch.py`` 派发）。

    并发去重仍由 ``try_claim_for_indexing_async`` 的数据库 CAS 保证；``doc_version`` 由
    投递方在投递那一刻锁定并随载荷传入，Worker 不回读活指针。
    """

    if input.request_id:
        bind_contextvars(request_id=input.request_id)
    try:
        # Worker 进程同步运行时配置覆盖层（走线程池，避免 30s 刷新窗口内的同步读阻塞循环）。
        await asyncio.to_thread(runtime_settings.ensure_runtime_overrides)
        # Worker 不走 ``app/main.py`` 启动路径，确保模型角色解析器已接上（幂等）。
        set_role_resolver(model_config_service.role_endpoint)

        db = async_session_factory()()
        try:
            try:
                chunk_count = await IndexingService().index_existing_document(
                    db,
                    input.document_id,
                    reparse=input.reparse,
                    doc_version=input.doc_version,
                    allow_success=input.allow_success,
                )
            except Exception as exc:  # noqa: BLE001 - 按可重试白名单分类处置
                if _is_retryable(exc) and ctx.retry_count < INDEX_MAX_RETRIES:
                    # 先释放租约再抛异常重试：否则下一次尝试的 CAS 会看到新鲜租约而静默跳过。
                    await async_rollback_now(db)
                    await document_repository.release_index_claim_async(
                        db, input.document_id, tenant_id=input.tenant_id
                    )
                    await async_commit_now(db)
                    raise
                await _mark_failed(db, input.document_id, exc)
                logger.exception(
                    "document indexing failed",
                    document_id=input.document_id,
                    tenant_id=input.tenant_id,
                    kb_id=input.kb_id,
                )
                raise NonRetryableError(str(exc)) from exc
        finally:
            # 不能省：被放弃的 checked-out 连接即使 dispose 也会停在 idle in transaction。
            await db.close()
        return {"document_id": input.document_id, "chunk_count": chunk_count}
    finally:
        if input.request_id:
            clear_contextvars()


__all__ = [
    "INDEX_MAX_RETRIES",
    "RETRYABLE_ERROR_CODES",
    "IndexDocumentInput",
    "_failure_message",
    "_is_retryable",
    "_mark_failed",
    "index_document_task",
]
