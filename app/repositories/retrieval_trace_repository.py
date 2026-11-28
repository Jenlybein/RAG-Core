"""归属索引的数据访问：唯一能碰 ``usage_events`` 表的一层。

**检索链路只写不读**。写侧只 ``flush`` 不 ``commit``（事务由 Service 收口，与其它仓储一致）。

读侧只有一处，而且**必须带租户**：控制台按 ``log_id`` 读回瀑布之前，先要证明「这一行
属于当前租户」（#103）；反馈提交前的归属校验也走它（#105）——那条路径要判的三件事
（存在 / ``trace_id`` 对得上 / 是当前租户的）本来就要在同一行上读完，分成两次查只会让
「跨租户」多一次泄露的机会。回读**不进检索链路**：链路一旦开始读这张表，旁路就变回主链
路的依赖，而这张表的意义正是「链路不需要它也能跑完」。

**读写都只有异步一种**（第 11 步）：三个读法在票 #128 换成 ``AsyncSession``，写侧
:func:`create` 随检索链路在票 #127 一起搬过来——同一条路径不许有两种写法，所以那个
「异步读 + 同步写」的过渡态没有留下来。
"""

from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.usage_event import UsageEvent

#: 切片计量行的端点标记（与 `chunk_ledger.INDEX_ENDPOINT` 同一个字面量）。
#: 这里是仓储层，不 import 服务层：两处各写一个常量比在仓储里 import 服务更轻，
#: 而它们的取值由一条用例钉住（`tests/test_trace_recent_listing.py`）。
INDEX_ENDPOINT: Final[str] = "index"


async def create(db: AsyncSession, trace: UsageEvent) -> UsageEvent:
    """写入一行归属索引：只 ``add`` + ``flush``，**不提交**（提交点是 ``app.db.transaction``）。

    ``add`` 是同步的（真 ``AsyncSession.add`` 也是同步），``flush`` 才要 ``await``——
    写成 ``await db.add(...)`` 会在真会话上当场 TypeError，而假替身若替它兜底就永远
    暴露不出来（见 ``tests/fake_db.py`` 里 ``AsyncRecordingSession`` 的说明）。
    """

    db.add(trace)
    await db.flush()
    return trace


async def get_by_id_for_tenant(
    db: AsyncSession, log_id: str, *, tenant_id: str
) -> UsageEvent | None:
    """按 ``id``（对外即 ``log_id``）**且** ``tenant_id`` 取一行；缺失与跨租户都返回 ``None``。

    租户是**强制参数、不是可选过滤器**：调用方拿到 ``None`` 一律按「不存在」处理，
    可区分的拒绝会泄露「这个 log_id 在别人那儿存在」。这条口径与
    ``document_repository.get_by_id_for_tenant`` 逐字同构，是 ADR-0006 的隔离精神在控制面
    这一侧的落地；无租户的按 id 读取本模块**不提供**（那张表的读者只有控制台与反馈）。

    实现上先按主键取、再在**这里**判租户，而不是把条件拼进一条 ``select``：主键查询走
    会话的 identity map，少一次 SQL 往返；而「不属于你就当不存在」是**这一层**的结论，
    拼不拼进 SQL 都得出同一个答案——放在一处，跨租户的口径就只有一份。真库与离线替身
    （``AsyncRecordingSession.get``）走的也是同一条路径。
    """

    row = await db.get(UsageEvent, log_id)
    if row is None or row.tenant_id != tenant_id:
        return None
    return row


async def get_by_trace_id_for_tenant(
    db: AsyncSession, trace_id: str, *, tenant_id: str
) -> UsageEvent | None:
    """按 ``trace_id`` 且 ``tenant_id`` 取一行（#106 的反查）。

    **为什么需要反查**：检索响应里只有 ``metadata.trace_id``（ADR-0010 第五次修订的红线：
    除该字段外逐字节不变），反馈与瀑布要的却是 ``log_id``；而 ``trace_id`` 是 ``log_id``
    的单向派生（sha256 前 32 位），**推不回去**。于是在控制面开一个只读反查，把「这根线」
    翻回「那一行」，而不是往数据面响应里加字段。

    租户同样是强制参数：跨租户与不存在一律 ``None``，与 ``get_by_id_for_tenant`` 同一口径。
    """

    statement = select(UsageEvent).where(
        UsageEvent.trace_id == trace_id, UsageEvent.tenant_id == tenant_id
    )
    return (await db.execute(statement)).scalar_one_or_none()


async def list_recent_for_tenant(
    db: AsyncSession, *, tenant_id: str, limit: int = 20
) -> list[UsageEvent]:
    """按时间倒序取本租户最近若干条归属索引（控制台「最近检索」列表）。

    **这是本模块唯一的「列表」读法，也是唯一一处不按 id 点查的地方**——所以它必须自带
    ``limit``：没有上限的列表查询在表长大之后会变成一次全表扫，而控制台只是让人「看最近
    几次」。上限由路由层的 query 参数给，默认 20、最大 100。

    只返回结构字段（`id` / `trace_id` / 时间 / 耗时 / 结局），**没有任何原文**：这张表本来
    就没有原文可返回（ADR-0021 决策 1），列表页因此不需要额外脱敏。

    ## 为什么排除 ``endpoint = "index"`` 的行

    这张表里还躺着**切片计量行**（`chunk_ledger` 在每次索引成功时记一条，用来算「今日切块
    额度」）。它们不是一次检索，语义上终端是 ``index``：``top_k=0``、``latency_ms=0``、
    ``kb_ids=[]``（那三列是检索侧的读数，在索引行上「不成立」，所以填 0/空，理由写在
    `chunk_ledger` 里）。把它们列进「最近检索」，界面上就是一片「0 库 / 0 ms」——

    真实撞见过：一次批量重建之后，检索记录页被十条计量行刷满，人以为检索全坏了。用量页读
    的是另一套聚合（`console_usage`），少这几行不影响任何口径。
    """

    statement = (
        select(UsageEvent)
        .where(
            UsageEvent.tenant_id == tenant_id,
            UsageEvent.endpoint != INDEX_ENDPOINT,
        )
        .order_by(UsageEvent.created_at.desc())
        .limit(limit)
    )
    return list((await db.execute(statement)).scalars().all())
