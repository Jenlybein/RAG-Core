"""建版本与回滚：把一份新正文变成下一个稿次，或把当前稿指针拨回某一旧稿
（#175 / #176，ADR-0005 D2 / D3 / D5）。

建版本是文档版本管理的第一条**用户可见**写路径：提交一份正文（JSON 或文件），得到一个新
稿次；提交与当前稿相同的东西被判「内容未变」；两个提交撞上同一个稿号时回「冲突，请重试」。
回滚是第二条：把指针拨回任意仍在保留窗口内的稿次，并让这篇文档**立刻能被检索到**。

## 顺序是契约（一步都不能颠倒）

1. **取文档**（按 id + 租户）：缺失与跨租户统一「不存在」，不泄露存在性；
2. **有效处理中则拒**：租约有效的 ``PROCESSING``（真的在跑）说明 Worker 正在写这篇文档的
   切片，这时切稿会让「哪一稿的切片」变成掷骰子。**排队中（4）不拒**：那一稿还没被任何
   Worker 接走，新提交就是「替换排队」——旧的投递迟到时会在抢占那一步抢不到（
   ``rowcount=0``），因此不会有两个任务同时跑（ADR-0034 决策一）；
3. **拿正文**：JSON 入口直接给；文件入口走**既有解析入口**（
   :func:`app.services.document_ingestion.parse_uploaded_bytes`），不在这里按扩展名分流；
4. **规范化 + 算校验和**：唯一入口 :mod:`app.utils.checksum`。判重、行里的 ``checksum``、
   之后的对账都读这一份（两套规范化迟早给出「同一份正文两个校验和」）；
5. **与当前稿比对**（在拿锁之前）：相同就回「内容未变」，**什么都不写**——不值得为一次
   没有改动的提交去锁文档行；
6. **锁文档行**（``SELECT ... FOR UPDATE``）：稿次时间轴就是文档行上的当前稿指针，锁它
   就等于锁住这条时间轴。锁内复核一次租约（守卫与锁之间的时间差里 Worker 可能刚好开工）；
7. **稿号 = max + 1**：算在锁内，后一个提交看到的一定是前一个写下的行；
8. **写新版本行（当前稿）+ 旧当前稿转归档 + 指针前移 + 文档正文同步 + 置排队中**；
9. **``flush``**：让 ``(document_id, version)`` 唯一约束在写路径里撞出来，映射成
   「冲突，请重试」（20029）。拖到提交才撞就只剩 500 了。

## 为什么判重在锁外、而写全在锁内

判重是**读**：它只决定「这次提交要不要继续」。放在锁外，一次重复提交不会排队等锁；
而锁一旦拿到，读到的一切（``max``、指针、租约）都必须是别人的提交已经落地的那个值。

## 副作用在 ``after_commit``

重建任务投递与关键词索引的「当前稿」翻转都登记在提交**之后**（见
:func:`_queue_side_effects`）：库先落地、副作用后发生。反过来的话，Worker 可能去读一行
还没提交的文档，而关键词索引会指向一个还不存在的稿次。

## 不做的事

按版本直查（#176 的读侧，见 :mod:`app.services.version_search`）。本模块负责「往前长一稿」
（:func:`create_version`）、「把指针拨回旧稿」（:func:`rollback_to_version`，#176）与「把窗口
外的稿子清掉」（:func:`purge_expired_versions`，#178）——三者是同一条时间轴的不同操作，
所以留在同一个服务里。

## 保留窗口（#178）

留最近 :data:`RETAIN_VERSIONS` 稿，窗口外的**归档**稿连切片带版本行一起清掉。三条口径：

* 窗口按**稿数**算（``当前稿号 - 保留稿数``），不按时间：一天改十稿的文档不会保留几十个
  工作日的切片；
* 只删 ``archived``，**当前稿永不删**——哪怕它是 v1 而指针在 v9（库里残留的低稿号当前行）；
* 删除走两维键：``doc_version=这一稿`` + ``generation=None``。这一稿的切片可能散落在
  **多个代**里（每重建一次写一套），按代收窄会留下旧代的幽灵切片，而它们永远不会被任何
  查询命中（检索按当前代取数），只会一直占着存储。

清理是**幂等**的：跑第二遍没有候选、不发语句。触发靠运维脚本
（``scripts/purge_document_versions.py``），本模块不引入任何调度。

**与回滚的关系**（#176 的「稿不存在」正是靠它造出来的）：清理会把这些稿的版本行整行删掉，
之后拿这个稿号回滚 / 直查只会得到「稿不存在」（20030）——不做墓碑。
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any

import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import AppError, ErrorCode
from app.db.transaction import after_commit
from app.models.document import Document
from app.models.document_version import (
    DOCUMENT_VERSION_ARCHIVED,
    DocumentVersion,
)
from app.repositories import (
    document_repository,
    document_version_repository,
    knowledge_base_repository,
)
from app.services.chunk_store import ChunkStore
from app.services.console_events import (
    EVENT_DOCUMENT_INDEXED,
    EVENT_DOCUMENT_QUEUED,
    schedule_console_event,
)
from app.services.document_ingestion import parse_uploaded_bytes
from app.services.document_service import admit_upload
from app.services.document_state import ensure_versionable
from app.services.document_storage import remove_document_file, store_version_file
from app.utils.checksum import checksum_of, normalize_text
from app.utils.id_generator import new_version_id
from app.utils.status import DocumentStatus

logger = structlog.get_logger(__name__)

#: 默认保留稿数（#178 / D10）。这是**业务参数**，不是技术参数：它决定「审计能回查几稿」，
#: 所以是源码里的常量，不读环境变量、不进配置中心。运维脚本的 ``--retain`` 可以按库 / 按
#: 次覆盖它（一次性动作），但默认值只有这一处。
RETAIN_VERSIONS = 3


@dataclass(frozen=True)
class RetentionPlan:
    """一次保留清理的**判定结果**（要清哪几稿），不含「删没删」。

    与「执行」分开，dry-run 才有东西可打印：脚本不写库时拿到的就是这一份，于是
    「dry-run 看到什么」与「``--apply`` 删什么」由同一段计算回答，不会两处漂移。
    """

    document_id: str
    #: 这篇文档的当前稿指针（窗口的起点）。
    current_version: int
    #: 这次生效的保留稿数（默认 :data:`RETAIN_VERSIONS`，脚本 ``--retain`` 可覆盖）。
    retain: int
    #: 窗口下界（含）：稿号 <= 它的归档稿在窗口外。
    floor: int
    #: 要清掉的稿号，**最新的排在前面**（稿号倒序；dry-run 先打印到近期那几稿）。
    expired_versions: tuple[int, ...]

    @property
    def is_empty(self) -> bool:
        """这一篇没有过期稿（窗口内 / 还没长到窗口外）。"""

        return not self.expired_versions

    @property
    def expired_count(self) -> int:
        """要清掉几稿。"""

        return len(self.expired_versions)


def retention_floor(current_version: int, retain: int | None = None) -> int:
    """窗口下界（含）：稿号 ``<=`` 它的归档稿在窗口外。

    按**稿数**算（``当前稿号 - 保留稿数``），与时间无关：窗口是稿号轴上的一段，不是日历上
    的一段。返回值可以 <= 0（这篇文档还没长到窗口外），此时任何稿号都不该被清——
    查询那一侧因此也不必发出去。
    """

    effective_retain = settings.RETENTION_DOCUMENT_VERSIONS if retain is None else retain
    return current_version - effective_retain


def retention_plan(
    *,
    document_id: str,
    current_version: int,
    archived_versions: Iterable[int],
    retain: int | None = None,
    pending_version: int | None = None,
    all_versions: Iterable[int] | None = None,
) -> RetentionPlan:
    """由文档全部版本按 ``version DESC`` 保留最新 ``retain`` 个并永不删除当前在线与待生效版本（#284）。

    纯函数，不碰库：
    - 窗口按 ``version DESC`` 取最新 ``retain`` 个版本，即使发生回滚（如 v5 → v1）也能稳定清理窗口外旧版；
    - 始终保护 ``current_version`` 与 ``pending_version``（无论其版本号是否在 top-N 内）；
    - 只淘汰 ``archived_versions`` 中不在保留集合内的版本，结果按版本号倒序返回。
    """

    effective_retain = settings.RETENTION_DOCUMENT_VERSIONS if retain is None else retain
    archived_list = list(archived_versions)
    if all_versions is not None:
        universe = set(all_versions)
    else:
        universe = set(archived_list) | {current_version}
        if pending_version is not None:
            universe.add(pending_version)

    sorted_all = sorted(universe, reverse=True)
    kept_window = set(sorted_all[: max(effective_retain, 0)])
    protected = {current_version}
    if pending_version is not None:
        protected.add(pending_version)
    keep = kept_window | protected

    expired = tuple(sorted((v for v in archived_list if v not in keep), reverse=True))
    floor = retention_floor(current_version, effective_retain)
    return RetentionPlan(
        document_id=document_id,
        current_version=current_version,
        retain=effective_retain,
        floor=floor,
        expired_versions=expired,
    )


async def plan_retention(
    db: AsyncSession, *, document: Document, retain: int | None = None
) -> RetentionPlan:
    """读出这篇文档的版本记录，算出这次要清哪几版（**只读**，dry-run 用它）。"""

    effective_retain = settings.RETENTION_DOCUMENT_VERSIONS if retain is None else retain
    rows = await document_version_repository.list_by_document(db, str(document.id))
    return _plan_from_rows(document=document, rows=rows, retain=effective_retain)


def _plan_from_rows(
    *, document: Document, rows: Sequence[DocumentVersion], retain: int
) -> RetentionPlan:
    archived_versions = [row.version for row in rows if row.status == DOCUMENT_VERSION_ARCHIVED]
    all_versions = [row.version for row in rows]
    return retention_plan(
        document_id=str(document.id),
        current_version=document.current_version,
        archived_versions=archived_versions,
        retain=retain,
        pending_version=getattr(document, "pending_version", None),
        all_versions=all_versions,
    )


def _remove_version_files(paths: Sequence[str]) -> None:
    for path in paths:
        remove_document_file(path)


async def purge_expired_versions(
    db: AsyncSession,
    *,
    document: Document,
    retain: int | None = None,
    stores: Sequence[ChunkStore] | None = None,
) -> RetentionPlan:
    """把窗口外的归档版本**连切片、版本记录与磁盘 ``.v<N>`` 源文件**清掉（不提交）。

    顺序是契约，一步都不能颠倒：
    1. 读取所有版本并按 ``version DESC`` 计算保留窗口（永不删 ``current_version`` / ``pending_version``）；
    2. 先删切片（向量 + 关键词，``doc_version=v, generation=None``）；
    3. 再删版本记录（``DELETE ... IN (...)``）；
    4. 在 ``after_commit`` 删除过期版本对应的磁盘 ``.v<N>`` 源文件（回滚时不删盘上文件）。
    """

    effective_retain = settings.RETENTION_DOCUMENT_VERSIONS if retain is None else retain
    rows = await document_version_repository.list_by_document(db, str(document.id))
    plan = _plan_from_rows(document=document, rows=rows, retain=effective_retain)
    if plan.is_empty:
        return plan

    expired_set = set(plan.expired_versions)
    kept_paths = {
        row.source_file_path
        for row in rows
        if row.version not in expired_set and row.source_file_path
    }
    if document.source_file_path:
        kept_paths.add(document.source_file_path)
    expired_paths = tuple(
        row.source_file_path
        for row in rows
        if row.version in expired_set
        and row.source_file_path
        and row.source_file_path not in kept_paths
    )

    from app.services.indexing_service import purge_document_chunks

    resolved = list(stores) if stores is not None else _default_chunk_stores()
    tenant_id = str(document.tenant_id)
    for version in plan.expired_versions:
        await purge_document_chunks(
            db,
            plan.document_id,
            tenant_id=tenant_id,
            stores=resolved,
            doc_version=version,
        )
    await document_version_repository.delete_versions(db, plan.document_id, plan.expired_versions)
    if expired_paths:
        after_commit(db, partial(_remove_version_files, expired_paths))

    logger.info(
        "document versions purged",
        document_id=plan.document_id,
        tenant_id=tenant_id,
        current_version=plan.current_version,
        retain=plan.retain,
        expired_versions=list(plan.expired_versions),
    )
    return plan


def _default_chunk_stores() -> list[ChunkStore]:
    """默认接线：与索引流水线同一份 ``build_chunk_stores``（向量 + 关键词）。

    惰性 import：``app.providers`` 那一批会按配置构造客户端，服务模块在导入时不该顺手
    把 Provider 全装一遍（脚本「导入即安全」这条也靠它）。
    """

    from app.providers.keyword_search import get_keyword_search_provider
    from app.providers.vectorstores import get_vector_store
    from app.services.chunk_store import build_chunk_stores

    return build_chunk_stores(get_vector_store(), get_keyword_search_provider())


def version_list_data(
    document: Document,
    rows: Sequence[DocumentVersion],
    *,
    include_content: bool = False,
) -> dict[str, Any]:
    """版本行 + 文档行 → 版本列表出参（**唯一**一处决定「一行给哪些字段」）。

    两个入口共用这一份：数据面（API Key，``GET /documents/{id}/versions``）与控制面
    （会话，``GET /console/documents/{id}/versions``）。两边各写一遍的下场是「控制面多一列、
    数据面少一列」，而前端共用一个版式——那种漂移不会报错，只会让某个页面上的数字缺口。

    ``char_count`` 是这一稿正文的**字符数**（``len``），与切块窗口那个 token 口径无关：
    正文默认不返回，于是「这一稿有多长」只能靠它回答。

    正文按需（``include_content``）：一批整篇正文的响应既大又慢，而列表的常见用途是
    「这篇文档改过几稿、哪一稿是哪天」。

    当前稿指针取**文档行**上的那一列，不取「状态是 current 的那一行」：指针是唯一真值，
    版本行的状态是它的派生（写路径保证两者一致，但读的时候只认指针）。
    """

    return {
        "document_id": str(document.id),
        "current_version": document.current_version,
        "pending_version": getattr(document, "pending_version", None),
        "items": [
            {
                "version": row.version,
                "status": row.status,
                "checksum": row.checksum,
                "char_count": len(row.content or ""),
                "created_at": row.created_at,
                "content": (row.content or "") if include_content else None,
            }
            for row in rows
        ],
    }


async def create_version(
    db: AsyncSession,
    *,
    tenant_id: str,
    document_id: str,
    content: str = "",
    filename: str | None = None,
    data: bytes = b"",
    request_id: str | None = None,
) -> dict:
    """提交一份新正文，以**零中断原子切换**方式落盘新版本并入队索引（#284）。

    关键不变量：
    1. 校验知识库 ``allowed_formats``（``admit_upload``，20028）与文件大小上限（20026，解析前拦截）；
    2. 文件解析走 ``asyncio.to_thread`` 避免阻塞事件循环；
    3. 仅插入新 ``DocumentVersion(status='archived')`` 并设置 ``documents.pending_version = N``、
       ``status = QUEUED``；**不提前修改 ``current_version`` / ``current_index_generation`` /
       ``content`` 或翻转 ES ``is_current``**，保证构建期间旧在线版本持续可检索；
    4. 仅在 Worker Tx2 写完新切片后原子切换在线指针与版本状态。
    """

    doc = await document_repository.get_by_id_for_tenant_async(db, document_id, tenant_id=tenant_id)
    if doc is None:
        raise AppError(ErrorCode.NOT_FOUND)

    ensure_versionable(doc)

    kb = await knowledge_base_repository.get_by_id_for_tenant(db, doc.kb_id, tenant_id=tenant_id)
    if kb is None:
        raise AppError(ErrorCode.KNOWLEDGE_BASE_NOT_FOUND)
    admit_upload(kb, filename=filename)

    if filename is not None and len(data) > settings.DOCUMENT_MAX_SIZE_MB * 1024 * 1024:
        raise AppError(ErrorCode.FILE_TOO_LARGE)

    text = await _resolve_text(filename=filename, content=content, data=data)
    checksum = checksum_of(text)
    if not text:
        raise AppError(ErrorCode.DOCUMENT_CONTENT_EMPTY, "提交的正文为空")

    baseline = await _current_draft_checksum(db, doc)
    if baseline == checksum:
        logger.info(
            "document version unchanged",
            document_id=document_id,
            tenant_id=tenant_id,
            doc_version=doc.current_version,
        )
        raise AppError(
            ErrorCode.DOCUMENT_VERSION_UNCHANGED,
            "提交的正文与当前版本一致，未创建新版本",
            data={"version": doc.current_version},
        )

    locked = await document_repository.lock_for_version(db, document_id, tenant_id=tenant_id)
    if locked is None:
        raise AppError(ErrorCode.NOT_FOUND)
    ensure_versionable(locked)

    previous_version = locked.current_version
    version = await document_version_repository.max_version(db, document_id) + 1

    source_file_path: str | None = None
    if filename is not None:
        source_file_path, _source_filename = store_version_file(
            tenant_id=tenant_id,
            document_id=document_id,
            version=version,
            filename=filename,
            data=data,
        )

    try:
        await document_version_repository.create(
            db,
            DocumentVersion(
                id=new_version_id(),
                document_id=document_id,
                version=version,
                content=text,
                source_file_path=source_file_path,
                checksum=checksum,
                # 待生效版本先以 archived 落库，待 Worker Tx2 成功后原子翻为 current（#284）。
                status=DOCUMENT_VERSION_ARCHIVED,
            ),
        )
    except IntegrityError:
        if source_file_path is not None:
            remove_document_file(source_file_path)
        logger.warning(
            "document version conflict",
            document_id=document_id,
            tenant_id=tenant_id,
            doc_version=version,
        )
        raise AppError(
            ErrorCode.DOCUMENT_VERSION_CONFLICT,
            "版本号冲突，请重试",
            data={"document_id": document_id, "version": version},
        ) from None

    # 保持 current_version / current_index_generation / content / source_file_path 指向旧在线版本，
    # 仅记录 pending_version 并置 QUEUED，等待 Worker Tx2 原子切换。
    locked.pending_version = version
    locked.status = DocumentStatus.QUEUED
    locked.error_message = None
    locked.index_claimed_at = None
    await db.flush()

    _queue_index_task(
        db,
        document_id=document_id,
        tenant_id=tenant_id,
        kb_id=locked.kb_id,
        request_id=request_id,
        doc_version=version,
    )

    logger.info(
        "document version created",
        document_id=document_id,
        tenant_id=tenant_id,
        kb_id=locked.kb_id,
        doc_version=version,
        previous_version=previous_version,
        is_file=filename is not None,
    )
    return {
        "document_id": document_id,
        "version": version,
        "previous_version": previous_version,
        "checksum": checksum,
        "status": DocumentStatus.QUEUED,
    }


async def rollback_to_version(
    db: AsyncSession,
    *,
    tenant_id: str,
    document_id: str,
    version: int,
    request_id: str | None = None,
) -> dict:
    """将目标历史版本 ``version`` 设为待生效版本并入队重建，实现零中断回滚（#284）。

    与新建版本同一状态机：入队与构建期间保持 ``current_version`` / ``current_index_generation`` /
    ``content`` / ES ``is_current`` 全部指向当前在线版本；仅在 Worker Tx2 写完目标版本切片后
    原子切换在线指针与版本状态。
    """

    doc = await document_repository.get_by_id_for_tenant_async(db, document_id, tenant_id=tenant_id)
    if doc is None:
        raise AppError(ErrorCode.NOT_FOUND)

    ensure_versionable(doc)

    locked = await document_repository.lock_for_version(db, document_id, tenant_id=tenant_id)
    if locked is None:
        raise AppError(ErrorCode.NOT_FOUND)
    ensure_versionable(locked)

    target = await document_version_repository.get_by_version(db, document_id, version)
    if target is None:
        raise AppError(
            ErrorCode.DOCUMENT_VERSION_NOT_FOUND,
            "要回滚到的版本不存在",
            data={"version": version},
        )

    previous_version = locked.current_version
    if version == previous_version:
        raise AppError(
            ErrorCode.DOCUMENT_VERSION_ALREADY_ACTIVE,
            "该版本已经是当前在线版本",
            data={"version": version},
        )

    locked.pending_version = version
    locked.status = DocumentStatus.QUEUED
    locked.error_message = None
    locked.index_claimed_at = None
    await db.flush()

    _queue_index_task(
        db,
        document_id=document_id,
        tenant_id=tenant_id,
        kb_id=locked.kb_id,
        request_id=request_id,
        doc_version=version,
    )

    logger.info(
        "document version rollback queued",
        document_id=document_id,
        tenant_id=tenant_id,
        kb_id=locked.kb_id,
        doc_version=version,
        previous_version=previous_version,
    )
    return {
        "document_id": document_id,
        "version": version,
        "previous_version": previous_version,
        "status": DocumentStatus.QUEUED,
    }


async def discard_pending_version(
    db: AsyncSession,
    *,
    tenant_id: str,
    document_id: str,
) -> dict[str, Any]:
    """取消失败的待生效版本草稿，恢复当前在线版本的健康成功态。

    前置条件：
    1. ``documents.pending_version IS NOT NULL`` 且 ``status == FAILED``；
    2. ``documents.current_index_generation IS NOT NULL``（文档已有健康的在线索引版本）。
    不满足任一条件时以 ``20015``（``PARAM_ERROR``）拒绝，不改任何列。
    """

    doc = await document_repository.get_by_id_for_tenant_async(db, document_id, tenant_id=tenant_id)
    if doc is None:
        raise AppError(ErrorCode.NOT_FOUND)

    locked = await document_repository.lock_for_version(db, document_id, tenant_id=tenant_id)
    if locked is None:
        raise AppError(ErrorCode.NOT_FOUND)

    if locked.pending_version is None or int(locked.status) != int(DocumentStatus.FAILED):
        raise AppError(
            ErrorCode.PARAM_ERROR,
            "当前没有可取消的失败待生效版本",
        )
    if locked.current_index_generation is None:
        raise AppError(
            ErrorCode.PARAM_ERROR,
            "文档尚无可用的在线索引版本，无法取消当前草稿",
        )

    discarded_version = int(locked.pending_version)
    locked.pending_version = None
    locked.error_message = None
    locked.status = DocumentStatus.SUCCESS
    await db.flush()

    schedule_console_event(
        db,
        tenant_id=tenant_id,
        event_type=EVENT_DOCUMENT_INDEXED,
        kb_id=locked.kb_id,
        document_id=document_id,
        status=int(DocumentStatus.SUCCESS),
    )

    logger.info(
        "document pending version discarded",
        document_id=document_id,
        tenant_id=tenant_id,
        kb_id=locked.kb_id,
        discarded_version=discarded_version,
        current_version=locked.current_version,
    )
    return {
        "document_id": document_id,
        "discarded_version": discarded_version,
        "current_version": int(locked.current_version),
        "status": int(DocumentStatus.SUCCESS),
    }


async def _resolve_text(*, filename: str | None, content: str, data: bytes) -> str:
    """把这次提交变成要存进版本记录的规范化正文；文件模式在线程池解析，避免阻塞事件循环。"""

    if filename is not None:
        parsed = await asyncio.to_thread(parse_uploaded_bytes, data, filename=filename)
        return normalize_text(parsed.content)
    return normalize_text(content)


async def _current_draft_checksum(db: AsyncSession, doc: Document) -> str:
    """当前在线版本的校验和：版本表优先，缺失时回落文档正文。"""

    current = await document_version_repository.get_by_version(db, str(doc.id), doc.current_version)
    if current is not None:
        return current.checksum
    return checksum_of(doc.content or "")


def _queue_index_task(
    db: AsyncSession,
    *,
    document_id: str,
    tenant_id: str,
    kb_id: str,
    request_id: str | None,
    doc_version: int,
) -> None:
    """登记「提交之后」投递重建任务（不再提前翻转 ES ``is_current``，由 Worker Tx2 提交后翻转）。"""

    from app.services.index_dispatch import DispatchPriority, enqueue_document

    after_commit(
        db,
        lambda: enqueue_document(
            document_id=document_id,
            tenant_id=tenant_id,
            kb_id=kb_id,
            request_id=request_id,
            reparse=False,
            doc_version=doc_version,
            priority=DispatchPriority.HIGH,
        ),
    )
    schedule_console_event(
        db,
        tenant_id=tenant_id,
        event_type=EVENT_DOCUMENT_QUEUED,
        kb_id=kb_id,
        document_id=document_id,
        status=int(DocumentStatus.QUEUED),
    )
