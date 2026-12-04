"""索引链路的**清扫器**：把「卡住」的东西自动收掉（#225 / #296）。

## 它解决的问题

改造前，「卡住」的处置全靠人手跑脚本：一篇文档的租约过期没人再抢，没有任何东西会主动
发现，症状是「文档一直显示索引中」，而运维只能靠用户报障来发现，再翻手册找脚本。

## 它做四件事（与 ADR-0034 决策七对应，整库构建那两步已随版本层删除）

| 症状 | 判据 | 处置 |
| --- | --- | --- |
| 产物不是最新一代 | 设置指纹不一致 / ``current_index_generation IS NULL`` | 按篇重投（``generation_sweep``），按 ``LOW`` 优先级，每轮有上限 |
| 文档停在 ``3`` 且租约已过期 | ``documents.index_claimed_at`` | 清空租约并按 ``LOW`` 优先级重投一次；超过重投上限就把这篇标成失败 |
| 看板 7d / 30d 没有汇总格 | ``usage_daily`` 缺当天的格 | 压今天的明细 + 补最近 30 天的洞 |
| 保留期到了的行还占着盘 | 归档稿 / 旧代 / 旧用量 | 每天一次清理 |

## 调度方式：Hatchet 原生定时任务 + Redis 节流锁（#296）

本模块已升级为 Hatchet 原生 ``on_crons`` 定时任务（:data:`index_sweeper_task`，每分钟触发，
不自动重试），取代早期进程内守护线程与同步事件循环桥接：

* 单一 Worker 进程直接原生 ``async / await`` 执行四项清扫动作；
* 仍保留 Redis ``SET NX EX`` 单实例锁（:data:`SWEEP_LOCK_KEY`）与用量汇总 / 保留期清理
  两把长周期节流锁（:data:`ROLLUP_LOCK_KEY` / :data:`RETENTION_LOCK_KEY`），保证多副本或
  异常重入场景下依然严格幂等。

## 为什么它不改状态、只调既有动作

清扫器**不发明任何新语义**：重投调既有的异步 ``enqueue_document(..., priority=DispatchPriority.LOW)``，
救租约调既有的 ``clear_stale_claim`` / ``mark_stale_as_failed``。这样「清扫出来的结论」与
「人工点重建走出来的结论」永远是同一条路径。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from typing import Any, Final

import structlog
from hatchet_sdk import Context

from app.core import redis_client
from app.db.base import now
from app.db.session_factory import async_session_factory
from app.db.transaction import async_commit_now, async_transaction
from app.hatchet_app import hatchet
from app.repositories import document_repository
from app.services import console_events, document_version_reconcile, generation_sweep, retention
from app.services.index_dispatch import DispatchPriority, enqueue_document
from app.services.usage_rollup import days_missing_rollup, rollup_day
from app.utils.status import DocumentStatus

logger = structlog.get_logger(__name__)

#: 清扫周期（秒）与 Hatchet 原生 cron 表达式：每分钟触发一次。
SWEEP_INTERVAL_SECONDS: Final[int] = 60
SWEEP_CRON: Final[str] = "* * * * *"

#: 单实例锁的键与 TTL。TTL 比周期长一半：持锁那一位跑完之前不会被别人抢走，而进程被
#: ``kill -9`` 之后最多等一个周期就能有人接手（不会留下一个永远不释放的锁）。
SWEEP_LOCK_KEY: Final[str] = "lock:index:sweeper"
SWEEP_LOCK_TTL_SECONDS: Final[int] = SWEEP_INTERVAL_SECONDS * 2

#: **用量汇总**的节流锁（第 17 步现场七）：节流 5 分钟，幂等覆写当天与昨天及最近 30 天缺口。
ROLLUP_LOCK_KEY: Final[str] = "lock:usage:rollup"
ROLLUP_INTERVAL_SECONDS: Final[int] = 300

#: 代落后扫描的进程内单调时钟节流周期（秒）：避免每 60 秒清扫周期都无条件扫全库。
GENERATION_SWEEP_INTERVAL_SECONDS: Final[int] = 300
_last_generation_sweep_at: float | None = None

#: 补射窗口：最近多少天里「有明细、没汇总格」的日子要顺手补。30 天与看板最长的窗口一致。
MISSED_DAY_LOOKBACK: Final[int] = 30

#: **保留期清理**的日节流（第 17 步现场八）：每天一次。
RETENTION_LOCK_KEY: Final[str] = "lock:retention:daily"
RETENTION_INTERVAL_SECONDS: Final[int] = 86_400

#: **只读版本对账**的日节流：每天一次，发现分歧打告警、绝不自动修改数据。
VERIFY_LOCK_KEY: Final[str] = "lock:verify:daily"
VERIFY_INTERVAL_SECONDS: Final[int] = 86_400

#: 单篇文档的租约过期后最多重投几次。超过就把它标成失败，避免永动机。
MAX_LEASE_REDISPATCH: Final[int] = 3

#: 租约「过期」的判据：抢占/心跳时间早于 ``now - LEASE_GRACE_SECONDS``。
LEASE_GRACE_SECONDS: Final[int] = 600


async def _try_acquire_lock(
    key: str,
    ttl_seconds: int,
    *,
    warning_message: str,
) -> bool:
    """尝试获取 Redis ``SET NX EX`` 分布式锁；Redis 不可达时记告警并返回 ``False``。"""

    try:
        client = redis_client.get_redis_client()
        return bool(await client.set(key, uuid.uuid4().hex, nx=True, ex=ttl_seconds))
    except Exception:  # noqa: BLE001 - 抢锁失败不该让清扫或节流任务抛错停摆
        logger.warning(warning_message)
        return False


async def _try_lock(ttl: int = SWEEP_LOCK_TTL_SECONDS) -> bool:
    """抢单实例锁；抢到返回真。"""

    return await _try_acquire_lock(
        SWEEP_LOCK_KEY,
        ttl,
        warning_message="index sweeper could not acquire the lock; skipping this round",
    )


async def _requeue_document_low_priority(
    *,
    document_id: str,
    tenant_id: str,
    kb_id: str,
    doc_version: int | None,
) -> None:
    """按 LOW 优先级重投文档索引任务，并广播控制面排队中事件。"""

    await enqueue_document(
        document_id=document_id,
        tenant_id=tenant_id,
        kb_id=kb_id,
        request_id=None,
        doc_version=doc_version,
        priority=DispatchPriority.LOW,
    )
    await console_events.publish_console_event(
        tenant_id=tenant_id,
        event_type=console_events.EVENT_DOCUMENT_QUEUED,
        kb_id=kb_id,
        document_id=document_id,
        status=int(DocumentStatus.QUEUED),
    )


async def rollup_usage_once(
    *, session_factory: Callable[[], Any] | None = None, today: date | None = None
) -> dict[str, int]:
    """把**今天与昨天**的明细压成 ``usage_daily`` 的格（幂等，外加最近 30 天缺口补射）。"""

    # 同一把**固定**键 + 5 分钟 TTL：跨进程也只有一个人在这 5 分钟里做汇总。
    if not await _try_acquire_lock(
        ROLLUP_LOCK_KEY,
        ROLLUP_INTERVAL_SECONDS,
        warning_message="usage rollup could not acquire the throttle; skipping",
    ):
        return {"rolled": 0}

    # 「今天」按 UTC 日历天算：与 ``usage_rollup.day_bounds`` 同一口径（列的标签是 UTC 天）。
    moment = today or datetime.now(timezone.utc).date()
    factory = session_factory or async_session_factory
    days = [moment - timedelta(days=1), moment]
    try:
        async with factory()() as db:
            days.extend(
                day
                for day in await days_missing_rollup(db, days=MISSED_DAY_LOOKBACK, today=moment)
                if day not in days
            )
    except Exception as exc:  # noqa: BLE001 - 问一句「有没有洞」失败不该挡住今天与昨天
        logger.warning("usage rollup gap scan failed", error=type(exc).__name__)

    rolled = 0
    for day in days:
        try:
            async with factory()() as db:
                async with async_transaction(db):
                    await rollup_day(db, day)
            rolled += 1
        except Exception as exc:  # noqa: BLE001 - 汇总失败不许影响清扫
            logger.warning("usage rollup failed", day=str(day), error=type(exc).__name__)
    if rolled:
        logger.info("usage rolled up", days=[str(day) for day in days], rolled=rolled)
    return {"rolled": rolled}


async def retention_once(
    *, session_factory: Callable[[], Any] | None = None, now: date | None = None
) -> dict[str, int]:
    """每天一次的保留期清理（第 17 步现场八）：文档归档稿 / 旧代切片 / 用量明细与汇总。

    三块各自独立短事务与异常隔离，任一方失败另两方照走；24 小时节流且失败不立即重试。
    """

    if not await _try_acquire_lock(
        RETENTION_LOCK_KEY,
        RETENTION_INTERVAL_SECONDS,
        warning_message="retention could not acquire the throttle; skipping",
    ):
        return {
            "events_deleted": 0,
            "daily_deleted": 0,
            "versions_purged": 0,
            "generation_chunks_purged": 0,
        }

    factory = session_factory or async_session_factory
    stats = {
        "events_deleted": 0,
        "daily_deleted": 0,
        "versions_purged": 0,
        "generation_chunks_purged": 0,
    }

    try:
        async with factory()() as db:
            version_outcome = await retention.purge_versions(db)
        stats["versions_purged"] = version_outcome.purged_versions
        if version_outcome.documents:
            logger.info(
                "retention purged archived drafts",
                documents=version_outcome.documents,
                purged_versions=version_outcome.purged_versions,
                failed_documents=version_outcome.failed_documents,
            )
    except Exception as exc:  # noqa: BLE001 - 清版本失败不许挡住清用量
        logger.warning("retention could not purge archived drafts", error=type(exc).__name__)

    try:
        async with factory()() as db:
            async with async_transaction(db):
                generation_outcome = await retention.purge_generations(db)
        stats["generation_chunks_purged"] = generation_outcome.purged_chunks
        if generation_outcome.purged_chunks:
            logger.info(
                "retention purged superseded index generations",
                documents=generation_outcome.documents,
                purged_chunks=generation_outcome.purged_chunks,
            )
    except Exception as exc:  # noqa: BLE001 - 回收旧代失败不许挡住用量清理
        logger.warning("retention could not purge old generations", error=type(exc).__name__)

    try:
        async with factory()() as db:
            async with async_transaction(db):
                usage_outcome = await retention.purge_usage(db, now=now)
        stats["events_deleted"] = usage_outcome.events_deleted
        stats["daily_deleted"] = usage_outcome.daily_deleted
        if usage_outcome.skipped_days:
            logger.warning(
                "retention kept usage detail whose daily cells are missing",
                days=usage_outcome.skipped_days,
            )
        logger.info(
            "retention purged usage rows",
            events_deleted=usage_outcome.events_deleted,
            daily_deleted=usage_outcome.daily_deleted,
            skipped_days=len(usage_outcome.skipped_days),
        )
    except Exception as exc:  # noqa: BLE001 - 清用量失败只留 warning
        logger.warning("retention could not purge usage rows", error=type(exc).__name__)

    return stats


async def reconcile_versions_once(
    *, session_factory: Callable[[], Any] | None = None
) -> dict[str, int]:
    """每天一次的只读版本对账：核对四条不变量，有分歧打 ERROR 告警但绝不写库。"""

    if not await _try_acquire_lock(
        VERIFY_LOCK_KEY,
        VERIFY_INTERVAL_SECONDS,
        warning_message="version reconcile could not acquire the throttle; skipping",
    ):
        return {"reconcile_disagreements": 0}

    factory = session_factory or async_session_factory
    try:
        async with factory()() as db:
            report = await document_version_reconcile.reconcile_document_versions(db)
        if report.has_disagreements:
            logger.error(
                "document version reconcile found disagreements",
                documents=report.documents,
                chunks=report.chunks,
                disagreements=report.disagreements,
                chunk_version_rows=len(report.chunk_version_rows),
                current_drafts=len(report.current_drafts),
                content_snapshots=len(report.content_snapshots),
                keyword_current_drafts=len(report.keyword_current_drafts),
            )
        else:
            logger.info(
                "document version reconcile ok",
                documents=report.documents,
                chunks=report.chunks,
                keyword_state=report.keyword_state,
            )
        return {"reconcile_disagreements": report.disagreements}
    except Exception as exc:  # noqa: BLE001 - 对账异常只留告警，不许拖垮清扫主流程
        logger.warning("document version reconcile failed", error=type(exc).__name__)
        return {"reconcile_disagreements": 0}


async def sweep_once(*, session_factory: Callable[[], Any] | None = None) -> dict[str, int]:
    """跑一遍清扫，返回这一轮各项处置的计数（给日志与测试断言用）。

    顺序固定：**先扫代落后，再救租约，最后汇总与清理**；所有重投均在事务提交后以
    :attr:`DispatchPriority.LOW` 原生异步派发。
    """

    global _last_generation_sweep_at
    factory = session_factory or async_session_factory
    async with factory()() as db:
        revived = 0

        # ── 1) 代落后：产物不是最新一代的篇，按篇准备重投（单调时钟节流 300 秒）────────
        monotonic_now = time.monotonic()
        stale_dispatches: list[generation_sweep.StaleDocumentDispatch] = []
        if (
            _last_generation_sweep_at is None
            or (monotonic_now - _last_generation_sweep_at) >= GENERATION_SWEEP_INTERVAL_SECONDS
        ):
            stale_dispatches = await generation_sweep.redispatch_stale_documents(db)
            _last_generation_sweep_at = monotonic_now

        # ── 2) 单篇租约过期：清掉租约，提交后再重投（spec 的「接了之后没声了」）────────
        stale_before = now() - timedelta(seconds=LEASE_GRACE_SECONDS)
        revived_dispatches: list[tuple[str, str, str, int, int]] = []
        failed_docs: list[tuple[str, str, str]] = []
        for document in await document_repository.list_stale_claims(
            db, claimed_before=stale_before
        ):
            attempts = int(document.redispatch_count or 0)
            if attempts >= MAX_LEASE_REDISPATCH:
                # 救不回来了：把它标成失败，让用户看到一个明确的结论，而不是永远转圈。
                await document_repository.mark_stale_as_failed(
                    db, document.id, tenant_id=str(document.tenant_id)
                )
                failed_docs.append((str(document.id), str(document.tenant_id), str(document.kb_id)))
                logger.warning(
                    "sweeper gave up on a document whose lease kept expiring",
                    document_id=document.id,
                    tenant_id=str(document.tenant_id),
                    kb_id=str(document.kb_id),
                    attempts=attempts,
                )
                continue
            # 先清租约、暂存投递载荷，待事务提交后再发布任务，防止 Worker 抢先看到旧租约（#281）。
            await document_repository.clear_stale_claim(
                db, document.id, tenant_id=str(document.tenant_id)
            )
            pending_ver = getattr(document, "pending_version", None)
            target_ver = (
                int(pending_ver)
                if pending_ver is not None
                else int(getattr(document, "current_version", 1) or 1)
            )
            revived_dispatches.append(
                (
                    str(document.id),
                    str(document.tenant_id),
                    str(document.kb_id),
                    target_ver,
                    attempts,
                )
            )

        # **必须先提交再投递与广播 SSE**：不提交的话，「置排队中 / 清租约 / 标失败」尚未可见，
        # Worker 抢早了会看到旧租约直接跳过，前端也会查到旧状态。
        await async_commit_now(db)

        stale_redispatched = 0
        for dispatch in stale_dispatches:
            await _requeue_document_low_priority(
                document_id=dispatch.document_id,
                tenant_id=dispatch.tenant_id,
                kb_id=dispatch.kb_id,
                doc_version=dispatch.doc_version,
            )
            stale_redispatched += 1
            logger.info(
                "sweeper requeued a document whose generation is behind",
                document_id=dispatch.document_id,
                tenant_id=dispatch.tenant_id,
                kb_id=dispatch.kb_id,
                doc_version=dispatch.doc_version,
            )
        if stale_redispatched:
            logger.info(
                "sweeper requeued documents whose generation is behind",
                count=stale_redispatched,
            )

        for document_id, tenant_id, kb_id in failed_docs:
            await console_events.publish_console_event(
                tenant_id=tenant_id,
                event_type=console_events.EVENT_DOCUMENT_FAILED,
                kb_id=kb_id,
                document_id=document_id,
                status=int(DocumentStatus.FAILED),
            )

        for document_id, tenant_id, kb_id, doc_version, attempts in revived_dispatches:
            await _requeue_document_low_priority(
                document_id=document_id,
                tenant_id=tenant_id,
                kb_id=kb_id,
                doc_version=doc_version,
            )
            revived += 1
            logger.info(
                "sweeper requeued a document whose worker never reported",
                document_id=document_id,
                tenant_id=tenant_id,
                kb_id=kb_id,
                doc_version=doc_version,
                attempts=attempts,
            )

        if stale_redispatched or revived:
            logger.info(
                "index sweeper finished",
                stale_redispatched=stale_redispatched,
                revived=revived,
            )

        # ── 3) 用量汇总（5 分钟节流 + 30 天缺口补射，排在保留期清理之前）──────────
        rolled = await rollup_usage_once(session_factory=factory)

        # ── 4) 保留期清理（24 小时节流）──────────────────────────────────────────
        retention_stats = await retention_once(session_factory=factory)

        # ── 5) 只读版本对账（24 小时节流，只告警不改库）─────────────────────────
        verify_stats = await reconcile_versions_once(session_factory=factory)
        return {
            "stale_redispatched": stale_redispatched,
            "revived": revived,
            "rolled": rolled["rolled"],
            **retention_stats,
            **verify_stats,
        }


@hatchet.task(
    name="index-sweeper",
    on_crons=[SWEEP_CRON],
    retries=0,
    execution_timeout=timedelta(minutes=10),
    schedule_timeout=timedelta(minutes=5),
)
async def index_sweeper_task(_input: None, ctx: Context) -> dict[str, int]:
    """Hatchet 原生定时清扫入口：每分钟触发，抢到单实例锁后执行一轮幂等清扫。"""

    if not await _try_lock():
        return {"skipped": 1}
    return await sweep_once()


__all__ = [
    "GENERATION_SWEEP_INTERVAL_SECONDS",
    "LEASE_GRACE_SECONDS",
    "MAX_LEASE_REDISPATCH",
    "RETENTION_LOCK_KEY",
    "ROLLUP_LOCK_KEY",
    "SWEEP_CRON",
    "SWEEP_INTERVAL_SECONDS",
    "SWEEP_LOCK_KEY",
    "VERIFY_INTERVAL_SECONDS",
    "VERIFY_LOCK_KEY",
    "index_sweeper_task",
    "reconcile_versions_once",
    "retention_once",
    "rollup_usage_once",
    "sweep_once",
]
