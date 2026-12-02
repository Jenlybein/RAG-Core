"""审计数据访问：唯一能碰 audit_logs 表的一层。

只写不改：审计是账本，**没有 update 也没有 delete**——能被改的账本不算账本。

三个动作全是 ``async``（票 #129 / #130）：控制面的审计列表是这张表唯一的读者，而写它的
两条路径（控制面各写入口、数据面上传）也都在异步栈上——搬一次就搬完，这里没有同步面。
分页必须在 SQL 里做（``LIMIT`` / ``OFFSET``），不是在应用层取全量再切片：审计表只会一直
变长，而「先取全量」的实现还会让 ``offset`` 的语义在数据量大一点时悄悄失效（它的代价随
历史线性上升，测试里永远看不出来）。
"""

from datetime import datetime, timezone

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_log import AuditLog

#: 筛选「系统动作（actor_id IS NULL）」的约定值。
SYSTEM_ACTOR_TOKEN = "__system__"


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _to_utc_naive(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


async def create(db: AsyncSession, entry: AuditLog) -> AuditLog:
    """写一条账本行（只 flush，不提交——它必须与业务写入同一笔事务）。"""

    db.add(entry)
    await db.flush()
    return entry


async def list_page(
    db: AsyncSession,
    *,
    limit: int,
    offset: int,
    action: str | None = None,
    q: str | None = None,
    actor_id: str | None = None,
    target: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> list[AuditLog]:
    """按时间倒序取「第 ``offset`` 条之后」的 ``limit`` 条；支持动作、关键词、操作者、目标与时间区间筛选。"""

    statement = (
        _filtered(
            action=action,
            q=q,
            actor_id=actor_id,
            target=target,
            start_at=start_at,
            end_at=end_at,
        )
        .order_by(AuditLog.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    return list((await db.execute(statement)).scalars().all())


async def count(
    db: AsyncSession,
    *,
    action: str | None = None,
    q: str | None = None,
    actor_id: str | None = None,
    target: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> int:
    """**这一筛选条件下**的总条数；全空时就是全表条数。"""

    statement = _apply_filters(
        select(func.count()).select_from(AuditLog),
        action=action,
        q=q,
        actor_id=actor_id,
        target=target,
        start_at=start_at,
        end_at=end_at,
    )
    return int((await db.execute(statement)).scalar_one())


async def list_distinct_actions(db: AsyncSession) -> list[str]:
    """全表去重后的动作列表（按字母升序），供前端下拉框展示完整可选项。"""

    statement = select(AuditLog.action).distinct().order_by(AuditLog.action.asc())
    rows = (await db.execute(statement)).scalars().all()
    return sorted({str(val) for val in rows if val})


def _filtered(
    *,
    action: str | None = None,
    q: str | None = None,
    actor_id: str | None = None,
    target: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> Select[tuple[AuditLog]]:
    """构造统一的 SQL 过滤条件，保证列表与总数使用完全一致的谓词。"""

    return _apply_filters(
        select(AuditLog),
        action=action,
        q=q,
        actor_id=actor_id,
        target=target,
        start_at=start_at,
        end_at=end_at,
    )


def _apply_filters(
    statement: Select,
    *,
    action: str | None = None,
    q: str | None = None,
    actor_id: str | None = None,
    target: str | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> Select:
    if action:
        statement = statement.where(AuditLog.action == action.strip())
    if actor_id:
        cleaned_actor = actor_id.strip()
        if cleaned_actor == SYSTEM_ACTOR_TOKEN:
            statement = statement.where(AuditLog.actor_id.is_(None))
        elif cleaned_actor:
            pattern = f"%{_escape_like(cleaned_actor)}%"
            statement = statement.where(AuditLog.actor_id.ilike(pattern, escape="\\"))
    if target:
        cleaned_target = target.strip()
        if cleaned_target:
            pattern = f"%{_escape_like(cleaned_target)}%"
            statement = statement.where(AuditLog.target.ilike(pattern, escape="\\"))
    if q:
        cleaned_q = q.strip()
        if cleaned_q:
            pattern = f"%{_escape_like(cleaned_q)}%"
            statement = statement.where(
                or_(
                    AuditLog.action.ilike(pattern, escape="\\"),
                    AuditLog.target.ilike(pattern, escape="\\"),
                    AuditLog.actor_id.ilike(pattern, escape="\\"),
                )
            )
    start_naive = _to_utc_naive(start_at)
    if start_naive is not None:
        statement = statement.where(AuditLog.created_at >= start_naive)
    end_naive = _to_utc_naive(end_at)
    if end_naive is not None:
        statement = statement.where(AuditLog.created_at <= end_naive)
    return statement
