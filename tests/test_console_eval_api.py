"""评测管理台控制面 HTTP 路由、鉴权边界、预算校验与反馈导出集成单测（#231）。"""

from __future__ import annotations

import importlib
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.core.passwords import hash_password
from app.db.session_factory import set_async_session_factory
from app.models.account import Account
from app.models.eval_dataset import EvalDataset
from app.models.eval_run import EvalRun
from app.models.retrieval_feedback import RetrievalFeedback
from app.models.usage_event import UsageEvent
from app.core.runtime_settings_cache import reset_settings_cache, set_settings_cache
from app.services import eval_dispatch, runtime_settings
from tests.fake_db import AsyncRecordingSession, RecordingSession, override_all_db


class _MemorySettingsCache:
    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self._data.get(key)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


def _world() -> dict[type, list[Any]]:
    return {
        Account: [
            Account(
                id="acc-admin",
                username="admin",
                password_hash=hash_password("AdminPass123!"),
                role="admin",
                tenant_id=None,
                status="active",
            ),
            Account(
                id="acc-user",
                username="tenant-user",
                password_hash=hash_password("UserPass123!"),
                role="user",
                tenant_id="t1",
                status="active",
            ),
        ],
        EvalDataset: [],
        EvalRun: [],
    }


@pytest.fixture
def console_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    main = importlib.import_module("app.main")
    console_deps = importlib.import_module("app.api.console_deps")

    saved = settings.model_dump()
    runtime_settings.reset_runtime_state()
    db = RecordingSession(rows=_world())
    cache = _MemorySettingsCache()
    set_settings_cache(cache)
    runtime_settings.set_session_factory(lambda: db)
    set_async_session_factory(lambda: AsyncRecordingSession(rows=db._rows))
    override_all_db(main.app, db)
    main.app.dependency_overrides[console_deps.get_runtime_settings_cache] = lambda: cache

    dispatched: list[dict[str, Any]] = []

    class _FakePublisher:
        def apply_async(self, *, kwargs: dict[str, Any], task_id: str, **_rest: Any) -> None:
            dispatched.append({"kwargs": kwargs, "task_id": task_id})

    eval_dispatch.set_eval_publisher(_FakePublisher())

    try:
        with TestClient(main.app) as client:
            yield client, db, dispatched
    finally:
        eval_dispatch.set_eval_publisher(None)
        main.app.dependency_overrides.clear()
        runtime_settings.reset_runtime_state()
        runtime_settings.set_session_factory(None)
        set_async_session_factory(None)
        reset_settings_cache()
        for key, value in saved.items():
            setattr(settings, key, value)


def _login(client: TestClient, username: str, password: str) -> None:
    resp = client.post("/console/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    assert resp.json()["code"] == 0


def test_eval_admin_endpoints_reject_unauthenticated_and_non_admin(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
) -> None:
    client, _db, _dispatched = console_env

    # 未登录 -> 20010
    assert client.get("/console/eval/datasets").json()["code"] == 20010
    assert client.post("/console/eval/datasets", json={}).json()["code"] == 20010
    assert client.post("/console/eval/datasets/export-feedback", json={}).json()["code"] == 20010
    assert client.post("/console/eval/runs/estimate", json={}).json()["code"] == 20010
    assert client.post("/console/eval/runs", json={}).json()["code"] == 20010
    assert client.get("/console/eval/runs").json()["code"] == 20010
    assert client.get("/console/eval/runs/run-1").json()["code"] == 20010

    # 普通租户用户 -> 20011
    _login(client, "tenant-user", "UserPass123!")
    assert client.get("/console/eval/datasets").json()["code"] == 20011
    assert client.post("/console/eval/datasets", json={}).json()["code"] == 20011
    assert client.post("/console/eval/datasets/export-feedback", json={}).json()["code"] == 20011
    assert client.post("/console/eval/runs/estimate", json={}).json()["code"] == 20011
    assert client.post("/console/eval/runs", json={}).json()["code"] == 20011
    assert client.get("/console/eval/runs").json()["code"] == 20011
    assert client.get("/console/eval/runs/run-1").json()["code"] == 20011


def test_admin_dataset_import_validation_and_list(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.routes import console_eval

    client, _db, _dispatched = console_env
    _login(client, "admin", "AdminPass123!")

    corpus = {"doc1": "# 标题\n\n退款将在 3 个工作日内原路退回。\n"}
    monkeypatch.setattr(console_eval, "_load_eval_corpus", lambda: corpus)

    # 非法题库（越界 span）应被拒绝
    bad_resp = client.post(
        "/console/eval/datasets",
        json={
            "id": "ds-bad",
            "name": "坏数据集",
            "payload": {
                "k": 5,
                "questions": [
                    {
                        "id": "q1",
                        "type": "fact",
                        "query": "退款多久？",
                        "relevant": [{"document": "doc1", "start": 0, "end": 9999}],
                    }
                ],
            },
        },
    )
    assert bad_resp.json()["code"] != 0

    # 合法题库导入成功并可列出
    good_resp = client.post(
        "/console/eval/datasets",
        json={
            "id": "ds-good",
            "name": "好数据集",
            "version": "v1",
            "payload": {
                "k": 5,
                "questions": [
                    {
                        "id": "q1",
                        "type": "fact",
                        "query": "退款多久？",
                        "relevant": [{"document": "doc1", "start": 0, "end": len(corpus["doc1"])}],
                    }
                ],
            },
        },
    )
    body = good_resp.json()
    assert body["code"] == 0
    assert body["data"]["dataset"]["id"] == "ds-good"
    assert body["data"]["dataset"]["question_count"] == 1
    assert body["data"]["validation"]["ok"] is True

    list_resp = client.get("/console/eval/datasets").json()
    assert list_resp["code"] == 0
    assert any(item["id"] == "ds-good" for item in list_resp["data"]["items"])


def test_admin_budget_estimate_and_run_dispatch(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
) -> None:
    client, db, dispatched = console_env
    _login(client, "admin", "AdminPass123!")

    # 预置一个 200 题的数据集，使 stage6 触发预算超限确认（200 * 1 = 200 LLM calls > 150）
    db._rows[EvalDataset].append(
        EvalDataset(
            id="ds-large",
            name="大题库",
            version="v1",
            k=5,
            question_count=200,
            corpus_hash="hash200",
            payload_json={"k": 5, "questions": []},
            source="custom",
        )
    )

    est_resp = client.post(
        "/console/eval/runs/estimate",
        json={"dataset_id": "ds-large", "select": "stage6"},
    ).json()
    assert est_resp["code"] == 0
    assert est_resp["data"]["requires_confirmation"] is True
    assert est_resp["data"]["total_llm_calls"] == 200

    # 未确认预算 -> 被拦截且不投递 Celery
    blocked = client.post(
        "/console/eval/runs",
        json={"dataset_id": "ds-large", "select": "stage6", "confirm_budget": False},
    ).json()
    assert blocked["code"] != 0
    assert len(dispatched) == 0

    # 显式确认后 -> 创建 EvalRun 并投递 Celery
    ok_resp = client.post(
        "/console/eval/runs",
        json={"dataset_id": "ds-large", "select": "stage6", "confirm_budget": True},
    ).json()
    assert ok_resp["code"] == 0
    run_id = ok_resp["data"]["id"]
    assert ok_resp["data"]["status"] == "queued"
    assert len(dispatched) == 1
    assert dispatched[0]["kwargs"] == {"run_id": run_id}
    assert dispatched[0]["task_id"] == f"eval:{run_id}"

    # 列表与详情可读
    runs_list = client.get("/console/eval/runs").json()
    assert runs_list["code"] == 0
    assert any(r["id"] == run_id for r in runs_list["data"]["items"])

    run_detail = client.get(f"/console/eval/runs/{run_id}").json()
    assert run_detail["code"] == 0
    assert run_detail["data"]["id"] == run_id
    assert run_detail["data"]["stages"] == ["stage6"]


def test_admin_export_feedback_draft(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.routes import console_eval

    client, _db, _dispatched = console_env
    _login(client, "admin", "AdminPass123!")

    async def _fake_export(_db: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "k": 5,
            "questions": [
                {
                    "id": "fb-1",
                    "type": "candidate",
                    "query": "低分问题",
                    "relevant": [],
                    "trap": [],
                    "note": "score=1",
                }
            ],
            "meta": {"source": "retrieval_feedback", "exported_count": 1},
        }

    monkeypatch.setattr(console_eval, "export_low_score_feedback_draft", _fake_export)
    resp = client.post(
        "/console/eval/datasets/export-feedback",
        json={"max_score": 2, "days": 7, "limit": 20},
    ).json()
    assert resp["code"] == 0
    assert resp["data"]["draft"]["meta"]["exported_count"] == 1
    assert resp["data"]["draft"]["questions"][0]["id"] == "fb-1"
