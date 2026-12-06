"""RAGAS 语义评测控制面「状态 / 历史列表 / 报告内容」端点的 PostgreSQL 验收（ADR-0012）。

覆盖三条关键回归：
1. **真路由绑定**：`GET /console/eval/side-evidence/{run_id}` 必须真正路由到 `side_evidence_status`
   并从 `ragas_eval_runs` 返回真实状态与 `judge_model`（绝不恒返回 `queued`）。
2. **列表按 `run_id` 倒序且遵守 `limit`**，管理员可见所有跑批（含 `tenant_id=None` 老记录）。
3. **报告读取校验 `run_id` 形状**，无报告时返回 `null` 而非空串。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.routes import console_eval
from app.models.ragas_eval import RagasEvalRun


def _make_run(
    run_id: str,
    *,
    tenant_id: str | None = "tenant_demo",
    status: str = "ok",
    judge_model: str | None = None,
    summary: dict[str, Any] | None = None,
    report: str | None = None,
    endpoints: list[str] | None = None,
    endpoints_summary: list[dict[str, Any]] | None = None,
) -> RagasEvalRun:
    return RagasEvalRun(
        run_id=run_id,
        tenant_id=tenant_id,
        status=status,
        judge_model=judge_model,
        summary=summary,
        report_markdown=report,
        endpoints=endpoints or ["rewrite"],
        endpoints_summary=endpoints_summary or [],
    )


def _plan_rows() -> list[Any]:
    from app.models.plan import PLAN_CODES, PLAN_PRESETS, plan_row_of

    rows: list[Any] = []
    for index, code in enumerate(PLAN_CODES, start=1):
        row = plan_row_of(PLAN_PRESETS[code])
        row.id = index
        rows.append(row)
    return rows


def _world(ragas_runs: list[RagasEvalRun]) -> dict[Any, list[Any]]:
    from app.core import passwords
    from app.models.account import Account
    from app.models.plan import Plan
    from app.models.tenant import Tenant

    tenant = Tenant(id="tenant_demo", name="Demo", plan_id=3, status="active")
    account = Account(
        id="00000000-0000-4000-8000-000000000002",
        tenant_id="tenant_demo",
        username="alice",
        password_hash=passwords.hash_password("user-password"),
        role="user",
        status="active",
    )
    admin = Account(
        id="00000000-0000-4000-8000-000000000003",
        tenant_id=None,
        username="root",
        password_hash=passwords.hash_password("admin-password"),
        role="admin",
        status="active",
    )
    return {
        Plan: _plan_rows(),
        Tenant: [tenant],
        Account: [account, admin],
        RagasEvalRun: ragas_runs,
    }


class _Store:
    def __init__(self) -> None:
        self.runs: dict[str, RagasEvalRun] = {}

    def add(self, row: RagasEvalRun) -> RagasEvalRun:
        self.runs[row.run_id] = row
        return row


@pytest.fixture
def ragas_store(monkeypatch: pytest.MonkeyPatch) -> _Store:
    store = _Store()

    async def _fake_get_run(_db: Any, run_id: str) -> RagasEvalRun | None:
        return store.runs.get(run_id)

    async def _fake_list_light(_db: Any, *, limit: int = 10) -> list[Any]:
        ordered = sorted(store.runs.values(), key=lambda r: r.run_id, reverse=True)[:limit]
        return [
            SimpleNamespace(
                run_id=r.run_id,
                status=r.status,
                judge_model=r.judge_model,
                error=r.error,
                progress=r.progress,
                summary=r.summary,
                dataset_id=r.dataset_id,
                dataset_version=r.dataset_version,
                dataset_fingerprint=r.dataset_fingerprint,
                query_variant=r.query_variant,
                endpoints=r.endpoints,
                endpoints_summary=r.endpoints_summary,
                has_report=bool(r.report_markdown),
            )
            for r in ordered
        ]

    monkeypatch.setattr(console_eval, "get_ragas_run", _fake_get_run)
    monkeypatch.setattr(console_eval, "list_ragas_runs_light", _fake_list_light)
    return store


@pytest.fixture
def asgi(ragas_store: _Store):
    """真应用 + 真登录拿到的会话 cookie；数据库换成内存假会话。"""

    import importlib

    from fastapi.testclient import TestClient

    from tests.fake_db import RecordingSession, override_all_db

    main = importlib.import_module("app.main")
    console_deps = importlib.import_module("app.api.console_deps")

    session = RecordingSession(rows=_world([]))
    override_all_db(main.app, session)
    main.app.dependency_overrides[console_deps.get_plan_cache] = lambda: None
    try:
        with TestClient(main.app) as client:
            assert (
                client.post(
                    "/console/login", json={"username": "root", "password": "admin-password"}
                ).json()["code"]
                == 0
            )
            yield client
    finally:
        main.app.dependency_overrides.clear()


class _Identity:
    def __init__(self, tenant_id: str | None) -> None:
        self.tenant_id = tenant_id


def test_the_status_route_reports_a_finished_run_not_queued(asgi, ragas_store: _Store) -> None:
    """回归：库记录说 `failed`，端点就必须回 `failed`（默认 L0 不返回全量 cases）。"""

    ragas_store.add(_make_run("20260101T000000Z", status="failed", report="# r"))

    body = asgi.get("/console/eval/side-evidence/20260101T000000Z").json()

    assert body["code"] == 0
    assert body["data"]["status"] == "failed"
    assert body["data"]["has_report"] is True
    assert body["data"]["cases"] == []


def test_the_status_route_passes_the_judge_model_through(asgi, ragas_store: _Store) -> None:
    """顺带钉住 `judge_model` 来自真实持久化记录。"""

    ragas_store.add(_make_run("20260102T000000Z", status="ok", judge_model="fake-judge-v1"))

    body = asgi.get("/console/eval/side-evidence/20260102T000000Z").json()

    assert body["data"]["status"] == "ok"
    assert body["data"]["judge_model"] == "fake-judge-v1"


def test_list_shows_all_runs_newest_first(ragas_store: _Store) -> None:
    """管理员看全部跑批（平台自检产物），按 run_id 倒序。"""

    ragas_store.add(_make_run("20260101T000000Z", summary={"context_precision": 0.5}))
    ragas_store.add(_make_run("20260102T000000Z", summary={"context_precision": 0.7}))
    ragas_store.add(_make_run("20260103T000000Z", tenant_id="tenant_other"))

    body = asyncio.run(
        console_eval.list_side_evidence_runs(
            limit=10,
            identity=_Identity(None),
            db=None,  # type: ignore[arg-type]
        )
    )
    items = body.data["items"]

    assert [item["run_id"] for item in items] == [
        "20260103T000000Z",
        "20260102T000000Z",
        "20260101T000000Z",
    ]
    assert items[1]["summary"]["context_precision"] == 0.7


def test_list_respects_the_limit(ragas_store: _Store) -> None:
    for day in range(1, 6):
        ragas_store.add(_make_run(f"2026010{day}T000000Z"))

    body = asyncio.run(
        console_eval.list_side_evidence_runs(
            limit=2,
            identity=_Identity("tenant_demo"),
            db=None,  # type: ignore[arg-type]
        )
    )

    assert len(body.data["items"]) == 2


def test_list_keeps_legacy_runs_without_a_tenant_field(ragas_store: _Store) -> None:
    """`tenant_id` 为空的历史回填跑批同样可见。"""

    ragas_store.add(_make_run("20251231T000000Z", tenant_id=None))

    body = asyncio.run(
        console_eval.list_side_evidence_runs(
            limit=10,
            identity=_Identity("tenant_demo"),
            db=None,  # type: ignore[arg-type]
        )
    )

    assert [item["run_id"] for item in body.data["items"]] == ["20251231T000000Z"]


def test_report_is_returned_as_markdown(ragas_store: _Store) -> None:
    ragas_store.add(_make_run("20260101T000000Z", report="# 语义评测报告\n\nCP 0.8\n"))

    body = asyncio.run(
        console_eval.read_side_evidence_report(
            run_id="20260101T000000Z",
            identity=_Identity("tenant_demo"),
            db=None,  # type: ignore[arg-type]
        )
    )

    assert body.data["report"] == "# 语义评测报告\n\nCP 0.8\n"


def test_admin_reads_a_report_from_any_tenant(ragas_store: _Store) -> None:
    """语义评测是平台自检，管理员可读全部跑批报告。"""

    ragas_store.add(_make_run("20260101T000000Z", tenant_id="tenant_other", report="# 报告\n"))

    body = asyncio.run(
        console_eval.read_side_evidence_report(
            run_id="20260101T000000Z",
            identity=_Identity(None),
            db=None,  # type: ignore[arg-type]
        )
    )

    assert body.data["report"] == "# 报告\n"


def test_an_illegal_run_id_shape_reads_nothing(ragas_store: _Store) -> None:
    """形状不对的 run_id 直接返回 None，不查库。"""

    body = asyncio.run(
        console_eval.read_side_evidence_report(
            run_id="../etc",
            identity=_Identity("tenant_demo"),
            db=None,  # type: ignore[arg-type]
        )
    )

    assert body.data["report"] is None


def test_a_missing_report_is_null_not_an_empty_string(ragas_store: _Store) -> None:
    ragas_store.add(_make_run("20260101T000000Z"))

    body = asyncio.run(
        console_eval.read_side_evidence_report(
            run_id="20260101T000000Z",
            identity=_Identity("tenant_demo"),
            db=None,  # type: ignore[arg-type]
        )
    )
    list_body = asyncio.run(
        console_eval.list_side_evidence_runs(
            limit=10,
            identity=_Identity("tenant_demo"),
            db=None,  # type: ignore[arg-type]
        )
    )

    assert body.data["report"] is None
    assert list_body.data["items"][0]["has_report"] is False
