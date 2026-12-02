"""代落后扫描（第 17 步现场九·第七步）：把「产物不是最新一代」的篇重新投一遍。

## 它补的是哪个洞

代下放到篇级之后，「这篇的产物是不是最新的」变成两个具体的问题：这一篇记下的切块参数
指纹是否等于**库当前设置**的指纹，以及它到底有没有产物（`current_index_generation` 为
`NULL`）。界面已经能按篇说出「N 篇待更新」（`count_stale_generations`），但**只有人能看见**
——没人点「重建」的时候，一个改过设置的库会永远停在旧切块上。

## 为什么不做成「改设置就自动重建」

改设置是控制面的一个请求，而重建是重活。在那个请求里顺手投 N 篇任务，会让一次设置保存
变成一次不可控的批量提交（一次点错就是整库重算，而且没有回手的余地）。放在**夜间**清扫
里则是：一次最多 `limit` 篇、每次跑完再说，反悔的窗口留到下一次运行。

## 两条判据同源

「这篇的产物是不是最新一代」是同一组三条件：`settings_hash` 从没记过 /
`current_index_generation IS NULL`（**一片产物都没有**，检索时被跳过）/ 指纹与**库当前设置**
不一致。界面上的「N 篇待更新」（`count_stale_generations`）与这里的判据指的就是这一组——
判据同源，定义在仓储层 `document_repository.stale_documents_filter`；本模块只负责另外两件事：
**什么时候跑**（夜间清扫）与**投给谁**（按单篇重建那条路重投）。

两处各写一份时，改一处漏一处不会报错——症状是界面说「都建好了」、夜里却重投一批，或者
界面说「12 篇」、点重建只投 5 篇。尤其 `current_index_generation IS NULL` 那一格是后来补上
的：一篇从没建成的 `SUCCESS` 文档，指纹可能恰好等于库当前设置（迁移回填时按生效版本参数
算的指纹），判据只比指纹的话它既不在「待更新」里，也永远不出现在检索结果里。

## 代价

* 每晚最多 `limit` 篇；库里真有一千篇待更新时要跑二十晚。这是有意的：宁可慢，也不要一夜
  之间把全库重算一遍、把队列堵住——检索在重建期间照旧服务当前代（这是代模型的好处）。
* 重投走的还是单篇重建那条路（`prepare_for_indexing` 置「排队中」→ `enqueue_document`），
  所以它与人工点重建**完全同一条规则**，不存在两套口径。
"""

from __future__ import annotations

from typing import Final

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.transaction import async_commit_now
from app.models.document import Document
from app.models.knowledge_base import KnowledgeBase, build_params_of
from app.repositories import document_repository
from app.repositories.document_repository import stale_documents_filter
from app.services.index_dispatch import enqueue_document
from app.services.index_generation import settings_fingerprint
from app.utils.status import DocumentStatus

logger = structlog.get_logger(__name__)

#: 夜间一次最多重投多少篇（理由见模块文档的「代价」）。
MAX_STALE_REDISPATCH_PER_NIGHT = 50

#: 批量落后重投路由至 build 队列，与常规上传/单篇重建队列隔离。
REBUILD_QUEUE: Final[str] = "build"


async def redispatch_stale_documents(
    db: AsyncSession, *, limit: int = MAX_STALE_REDISPATCH_PER_NIGHT
) -> int:
    """把索引版本落后的篇重新排队，返回这一轮**真的投出去**的篇数。

    严格遵守「先落库提交，再发布 Celery 任务」（#281）：所有 ``prepare_for_indexing_async``
    完成后统一 ``await async_commit_now(db)``，提交成功后再逐篇 ``enqueue_document`` 并显式
    携带 ``doc_version`` 与 ``queue="build"``，杜绝 Worker 抢先消费撞 CAS 丢单或落回默认队列。
    """

    if limit <= 0:
        return 0

    kbs = (await db.execute(select(KnowledgeBase))).scalars().all()
    prepared_dispatches: list[tuple[str, str, str, int]] = []

    for kb in kbs:
        remaining = limit - len(prepared_dispatches)
        if remaining <= 0:
            break
        # 指纹在 Python 里算：它要读库行的设置并过一道规范键集（`build_params_of`），
        # 写成 SQL 等于把那份规则抄第二遍。
        fingerprint = settings_fingerprint(build_params_of(kb))
        rows = (
            await db.execute(
                select(Document.id, Document.tenant_id, Document.current_version)
                .where(
                    Document.kb_id == str(kb.id),
                    Document.tenant_id == str(kb.tenant_id),
                    Document.status == DocumentStatus.SUCCESS,
                    stale_documents_filter(fingerprint),
                )
                .order_by(Document.updated_at)
                .limit(remaining)
            )
        ).all()

        for document_id, tenant_id, current_version in rows:
            tenant = str(tenant_id)
            # `allow_success=True`：这里要的正是「已经是成功、但索引版本过时」那一批。
            prepared = await document_repository.prepare_for_indexing_async(
                db, str(document_id), tenant_id=tenant, allow_success=True
            )
            if not prepared:
                # 刚被别处（人工重建、另一个清扫器）抢先置成排队/索引中：跳过，不改口径。
                continue
            prepared_dispatches.append(
                (str(document_id), tenant, str(kb.id), int(current_version))
            )

    if not prepared_dispatches:
        return 0

    # 先提交「排队中」状态，再投递 Celery 任务，避免 Worker 抢占时事务尚未可见。
    await async_commit_now(db)

    for document_id, tenant_id, kb_id, doc_version in prepared_dispatches:
        enqueue_document(
            document_id=document_id,
            tenant_id=tenant_id,
            kb_id=kb_id,
            request_id=None,
            doc_version=doc_version,
            queue=REBUILD_QUEUE,
        )
        logger.info(
            "sweeper requeued a document whose generation is behind",
            document_id=document_id,
            tenant_id=tenant_id,
            kb_id=kb_id,
            doc_version=doc_version,
        )

    return len(prepared_dispatches)
