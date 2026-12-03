"""`python -m app.db.bootstrap` 幂等套餐播种测试（Spec #299 / Ticket #300）。

验证：
1. `plans` 表为空时，bootstrap 一次性播种 4 档默认套餐（`free / plus / pro / max`）；
2. `plans` 表非空（含运营手工修改过的套餐额度）时，再次运行 bootstrap 整表跳过，不覆盖运营改动。
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db import bootstrap
from app.models.plan import PLAN_CODES, Plan


@pytest.fixture
def plan_session_factory() -> Iterator[sessionmaker[Session]]:
    engine = create_engine("sqlite:///:memory:")
    Plan.__table__.create(engine)
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_bootstrap_seeds_default_plans_when_empty(
    plan_session_factory: sessionmaker[Session],
) -> None:
    stats = bootstrap.run_bootstrap(session_factory=plan_session_factory)

    assert stats.inserted == len(PLAN_CODES)
    assert stats.skipped == 0

    with plan_session_factory() as db:
        rows = db.execute(select(Plan).order_by(Plan.id)).scalars().all()
        assert [row.code for row in rows] == list(PLAN_CODES)


def test_bootstrap_is_idempotent_and_preserves_operator_edits(
    plan_session_factory: sessionmaker[Session],
) -> None:
    first = bootstrap.run_bootstrap(session_factory=plan_session_factory)
    assert first.inserted == len(PLAN_CODES)

    # 模拟运营在管理台修改了 free 档的日配额与名称
    with plan_session_factory() as db:
        free_plan = db.execute(select(Plan).where(Plan.code == "free")).scalar_one()
        free_plan.name = "自定义免费版"
        free_plan.retrieve_daily = 9999
        db.commit()

    # 二次运行 bootstrap：应整表跳过，不得覆盖运营改动
    second = bootstrap.run_bootstrap(session_factory=plan_session_factory)
    assert second.inserted == 0
    assert second.skipped == len(PLAN_CODES)

    with plan_session_factory() as db:
        free_plan = db.execute(select(Plan).where(Plan.code == "free")).scalar_one()
        assert free_plan.name == "自定义免费版"
        assert free_plan.retrieve_daily == 9999


def test_bootstrap_main_returns_zero(
    monkeypatch: pytest.MonkeyPatch,
    plan_session_factory: sessionmaker[Session],
) -> None:
    monkeypatch.setattr(bootstrap, "SessionLocal", plan_session_factory)
    assert bootstrap.main() == 0
