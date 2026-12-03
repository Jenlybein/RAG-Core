"""数据库迁移后的幂等初始化入口（``python -m app.db.bootstrap``）。

紧随 ``alembic upgrade head`` 运行：仅在 ``plans`` 表为空时播种 4 档默认套餐
（``free / plus / pro / max``）；若表中已有数据（含运营在控制台修改过的配额）则整表跳过，
绝不覆盖运营改动。
"""

from __future__ import annotations

import sys
from collections.abc import Callable

import structlog
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.services.identity_seeding import PlanSeedStats, seed_plans

logger = structlog.get_logger(__name__)


def run_bootstrap(
    *,
    session_factory: Callable[[], Session] | None = None,
) -> PlanSeedStats:
    """幂等播种默认套餐，返回播种统计。"""

    factory = session_factory if session_factory is not None else SessionLocal
    with factory() as db:
        stats = seed_plans(db)
    logger.info(
        "db bootstrap plans completed",
        inserted=stats.inserted,
        skipped=stats.skipped,
    )
    return stats


def main() -> int:
    """CLI 入口：供 ``python -m app.db.bootstrap`` 与 Docker ``migrate`` 服务调用。"""

    run_bootstrap()
    return 0


if __name__ == "__main__":
    sys.exit(main())
