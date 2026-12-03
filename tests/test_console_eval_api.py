"""评测管理台控制面 HTTP 路由、鉴权边界、预算校验与反馈导出集成单测（#231）。"""

from __future__ import annotations

import importlib
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.core.passwords import hash_password
from app.core.runtime_settings_cache import reset_settings_cache, set_settings_cache
from app.db.session_factory import set_async_session_factory
from app.models.account import Account
from app.models.eval_dataset import EvalDataset
from app.models.eval_run import EvalRun
from app.services import runtime_settings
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
def console_env(monkeypatch: pytest.MonkeyPatch, _offline_dispatch: Any) -> Any:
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

    eval_recorder = _offline_dispatch.eval

    try:
        with TestClient(main.app) as client:
            yield client, db, eval_recorder
    finally:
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
    assert (
        client.get("/console/eval/compare?base_run_id=r1&target_run_id=r2").json()["code"] == 20010
    )
    assert client.post("/console/eval/runs/run-1/baseline").json()["code"] == 20010
    assert client.get("/console/eval/runs/run-1/report").json()["code"] == 20010

    # 普通租户用户 -> 20011
    _login(client, "tenant-user", "UserPass123!")
    assert client.get("/console/eval/datasets").json()["code"] == 20011
    assert client.post("/console/eval/datasets", json={}).json()["code"] == 20011
    assert client.post("/console/eval/datasets/export-feedback", json={}).json()["code"] == 20011
    assert client.post("/console/eval/runs/estimate", json={}).json()["code"] == 20011
    assert client.post("/console/eval/runs", json={}).json()["code"] == 20011
    assert client.get("/console/eval/runs").json()["code"] == 20011
    assert client.get("/console/eval/runs/run-1").json()["code"] == 20011
    assert (
        client.get("/console/eval/compare?base_run_id=r1&target_run_id=r2").json()["code"] == 20011
    )
    assert client.post("/console/eval/runs/run-1/baseline").json()["code"] == 20011
    assert client.get("/console/eval/runs/run-1/report").json()["code"] == 20011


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
    console_env: tuple[TestClient, RecordingSession, Any],
) -> None:
    client, db, eval_recorder = console_env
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

    # 未确认预算 -> 被拦截且不投递 Hatchet
    blocked = client.post(
        "/console/eval/runs",
        json={"dataset_id": "ds-large", "select": "stage6", "confirm_budget": False},
    ).json()
    assert blocked["code"] != 0
    assert len(eval_recorder.calls) == 0

    # 显式确认后 -> 创建 EvalRun、投递 Hatchet 并持久化 hatchet_run_id
    ok_resp = client.post(
        "/console/eval/runs",
        json={"dataset_id": "ds-large", "select": "stage6", "confirm_budget": True},
    ).json()
    assert ok_resp["code"] == 0
    run_id = ok_resp["data"]["id"]
    assert ok_resp["data"]["status"] == "queued"
    assert len(eval_recorder.calls) == 1
    assert eval_recorder.calls[0]["payload"] == {"run_id": run_id, "resume": False}
    expected_hatchet_run_id = eval_recorder.calls[0]["run_id"]
    assert expected_hatchet_run_id
    assert ok_resp["data"]["hatchet_run_id"] == expected_hatchet_run_id

    # 列表与详情可读，且已持久化 hatchet_run_id
    runs_list = client.get("/console/eval/runs").json()
    assert runs_list["code"] == 0
    assert any(r["id"] == run_id for r in runs_list["data"]["items"])

    run_detail = client.get(f"/console/eval/runs/{run_id}").json()
    assert run_detail["code"] == 0
    assert run_detail["data"]["id"] == run_id
    assert run_detail["data"]["stages"] == ["stage6"]
    assert run_detail["data"]["hatchet_run_id"] == expected_hatchet_run_id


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


def _seed_eval_run(
    run_id: str,
    *,
    dataset_id: str = "ds-v1",
    dataset_version: str = "v1",
    corpus_hash: str = "hash-a",
    hit_at_1: float = 0.6,
    is_baseline: bool = False,
) -> EvalRun:
    return EvalRun(
        id=run_id,
        dataset_id=dataset_id,
        run_type="stage",
        stages=["stage3"],
        status="ok",
        is_baseline=is_baseline,
        config_snapshot={"top_k": 5, "min_overlap": 0.3},
        comparability_key={
            "dataset_id": dataset_id,
            "dataset_version": dataset_version,
            "corpus_hash": corpus_hash,
            "k": 5,
            "min_overlap": 0.3,
            "scoring_criterion": "span_overlap",
        },
        summary_metrics={
            "stages_detail": [
                {
                    "stage": "stage3",
                    "stage_name": "Stage 3",
                    "split_strategy": "structure",
                    "summary": {
                        "count": 10,
                        "total_cases": 10,
                        "k": 5,
                        "ranking": {
                            "hit_at_1": hit_at_1,
                            "hit_at_5": 0.85,
                            "mrr": 0.72,
                            "recall_at_5": 0.8,
                        },
                        "set_gate": {"cp_at_5": 0.2, "cr_at_5": 0.8},
                        "delivered_volume": {
                            "avg_delivered_chars": 1200.0,
                            "avg_delivered_tokens": 300.0,
                        },
                        "by_type": {
                            "fact": {
                                "count": 10,
                                "hit_at_1": hit_at_1,
                                "hit_at_k": 0.85,
                                "mrr": 0.72,
                                "recall_at_k": 0.8,
                                "cp_at_k": 0.2,
                                "cr_at_k": 0.8,
                                "avg_delivered_chars": 1200.0,
                                "avg_delivered_tokens": 300.0,
                            }
                        },
                    },
                    "operational": {"p50_ms": 100.0, "p95_ms": 200.0},
                }
            ]
        },
    )


def test_admin_compare_runs_baseline_and_report(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    client, db, _dispatched = console_env
    _login(client, "admin", "AdminPass123!")

    r1 = _seed_eval_run("run-1", hit_at_1=0.6, is_baseline=True)
    r2 = _seed_eval_run("run-2", hit_at_1=0.75, is_baseline=False)
    r3 = _seed_eval_run("run-3", corpus_hash="hash-different", hit_at_1=0.9)
    db._rows[EvalRun].extend([r1, r2, r3])

    to_thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def _recording_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _recording_to_thread)

    # 可比对比（且通过 asyncio.to_thread 卸载同步读盘与 Bootstrap 计算）
    cmp_ok = client.get("/console/eval/compare?base_run_id=run-1&target_run_id=run-2").json()
    assert cmp_ok["code"] == 0
    assert "compare_runs" in to_thread_calls
    assert cmp_ok["data"]["comparable"] is True
    assert cmp_ok["data"]["overall_delta"]["hit_at_1"] == 0.15
    assert "fact" in cmp_ok["data"]["by_type_delta"]

    # 不可比阻断
    cmp_bad = client.get("/console/eval/compare?base_run_id=run-1&target_run_id=run-3").json()
    assert cmp_bad["code"] == 0
    assert cmp_bad["data"]["comparable"] is False
    assert cmp_bad["data"]["overall_delta"] is None
    assert len(cmp_bad["data"]["reasons"]) >= 1

    # 切换基线
    bl_resp = client.post("/console/eval/runs/run-2/baseline").json()
    assert bl_resp["code"] == 0
    assert bl_resp["data"]["is_baseline"] is True
    assert r1.is_baseline is False
    assert r2.is_baseline is True

    # 下载/读取 Markdown 评测效果报告
    rep_json = client.get("/console/eval/runs/run-2/report").json()
    assert rep_json["code"] == 0
    assert "阶段指标总览" in rep_json["data"]["report"]
    assert "stage3" in rep_json["data"]["report"]
    assert "hit@1" in rep_json["data"]["report"]

    rep_dl = client.get("/console/eval/runs/run-2/report?download=true")
    assert rep_dl.status_code == 200
    assert "text/markdown" in rep_dl.headers["content-type"]
    assert "attachment" in rep_dl.headers.get("content-disposition", "")


def test_admin_datasets_auto_provides_builtin_golden_v1_and_suite_r_dispatch(
    console_env: tuple[TestClient, RecordingSession, Any],
) -> None:
    """空库下自动列出内置 201 题 golden-v1，且支持默认 dataset_id 与 suite_r 预估/触发。"""
    client, _db, eval_recorder = console_env
    _login(client, "admin", "AdminPass123!")

    # 空库下 GET /console/eval/datasets 自动补齐 golden-v1
    ds_resp = client.get("/console/eval/datasets").json()
    assert ds_resp["code"] == 0
    golden = next((item for item in ds_resp["data"]["items"] if item["id"] == "golden-v1"), None)
    assert golden is not None
    assert golden["question_count"] == 201
    assert golden["corpus_hash"]

    # estimate 省略 dataset_id 时默认使用 golden-v1，并支持 suite_r
    est_resp = client.post(
        "/console/eval/runs/estimate",
        json={"run_type": "suite_r", "conditions": ["A", "B"]},
    ).json()
    assert est_resp["code"] == 0
    assert est_resp["data"]["question_count"] == 201
    assert est_resp["data"]["total_llm_calls"] == 201 * 2

    # 触发 suite_r（超阈值需 confirm_budget=True）
    trig_resp = client.post(
        "/console/eval/runs",
        json={"run_type": "suite_r", "conditions": ["A", "B"], "confirm_budget": True},
    ).json()
    assert trig_resp["code"] == 0
    assert trig_resp["data"]["run_type"] == "suite_r"
    assert trig_resp["data"]["dataset_id"] == "golden-v1"
    assert trig_resp["data"]["stages"] == ["A", "B"]
    assert len(eval_recorder.calls) == 1
    assert eval_recorder.calls[0]["payload"] == {"run_id": trig_resp["data"]["id"], "resume": False}


def test_admin_trigger_cancel_and_resume_persist_hatchet_run_id_and_cancel_natively(
    console_env: tuple[TestClient, RecordingSession, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """触发 / 取消 / 续跑评测走原生异步 Hatchet 投递，持久化并精准取消 hatchet_run_id（无 to_thread）。"""
    import asyncio

    client, db, eval_recorder = console_env
    _login(client, "admin", "AdminPass123!")

    to_thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def _recording_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _recording_to_thread)

    # 1) trigger_eval_run -> 持久化首个 hatchet_run_id
    db._rows[EvalDataset].append(
        EvalDataset(
            id="ds-small",
            name="小题库",
            version="v1",
            k=5,
            question_count=2,
            corpus_hash="hash2",
            payload_json={"k": 5, "questions": []},
            source="custom",
        )
    )
    trig = client.post(
        "/console/eval/runs",
        json={"dataset_id": "ds-small", "select": "stage1"},
    ).json()
    assert trig["code"] == 0
    run_id = trig["data"]["id"]
    assert eval_recorder.calls[-1]["payload"] == {"run_id": run_id, "resume": False}
    first_hatchet_id = eval_recorder.calls[-1]["run_id"]
    assert trig["data"]["hatchet_run_id"] == first_hatchet_id

    row = next(r for r in db._rows[EvalRun] if r.id == run_id)
    assert row.hatchet_run_id == first_hatchet_id

    # 2) cancel_eval_run -> 按持久化的 hatchet_run_id 调用 Hatchet 原生异步取消
    cancel = client.post(f"/console/eval/runs/{run_id}/cancel").json()
    assert cancel["code"] == 0
    assert cancel["data"]["status"] == "failed"
    assert eval_recorder.cancelled == [first_hatchet_id]

    # 3) resume_eval_run -> 续跑派发新 run，并覆写持久化为新的 hatchet_run_id，POST 响应直接返回新 ID
    resume = client.post(f"/console/eval/runs/{run_id}/resume").json()
    assert resume["code"] == 0
    assert resume["data"]["status"] == "queued"
    assert eval_recorder.calls[-1]["payload"] == {"run_id": run_id, "resume": True}
    second_hatchet_id = eval_recorder.calls[-1]["run_id"]
    assert second_hatchet_id != first_hatchet_id
    assert resume["data"]["hatchet_run_id"] == second_hatchet_id
    assert row.hatchet_run_id == second_hatchet_id

    # 4) 再次取消 -> 取消的是续跑后的新 hatchet_run_id
    cancel_again = client.post(f"/console/eval/runs/{run_id}/cancel").json()
    assert cancel_again["code"] == 0
    assert eval_recorder.cancelled == [first_hatchet_id, second_hatchet_id]

    # 5) 历史记录无 hatchet_run_id 时取消仍正常落库失败，不发起空取消请求
    legacy_row = EvalRun(
        id="run-legacy-no-hatchet",
        dataset_id="ds-small",
        run_type="stage",
        stages=["stage1"],
        status="queued",
        config_snapshot={"top_k": 5},
        comparability_key={"dataset_id": "ds-small"},
        hatchet_run_id=None,
    )
    db._rows[EvalRun].append(legacy_row)
    cancel_legacy = client.post("/console/eval/runs/run-legacy-no-hatchet/cancel").json()
    assert cancel_legacy["code"] == 0
    assert cancel_legacy["data"]["status"] == "failed"
    assert eval_recorder.cancelled == [first_hatchet_id, second_hatchet_id]

    assert to_thread_calls == []


def test_admin_cancel_eval_run_returns_200_when_hatchet_cancel_fails(
    console_env: tuple[TestClient, RecordingSession, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """远端 Hatchet 取消接口异常时，DB 终态已提交，cancel 接口仍返回 HTTP 200 且状态为 failed。"""
    from app.api.routes import console_eval

    client, db, _eval_recorder = console_env
    _login(client, "admin", "AdminPass123!")

    run_row = EvalRun(
        id="run-cancel-remote-err",
        dataset_id="ds-small",
        run_type="stage",
        stages=["stage1"],
        status="running",
        config_snapshot={"top_k": 5},
        comparability_key={"dataset_id": "ds-small"},
        hatchet_run_id="hatchet-run-unreachable-1",
    )
    db._rows[EvalRun].append(run_row)

    cancel_attempts: list[str] = []

    async def _failing_cancel(*, hatchet_run_id: str) -> None:
        cancel_attempts.append(hatchet_run_id)
        raise RuntimeError("hatchet REST endpoint unreachable")

    monkeypatch.setattr(console_eval, "cancel_dispatched_eval_run", _failing_cancel)

    resp = client.post("/console/eval/runs/run-cancel-remote-err/cancel")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["data"]["status"] == "failed"
    assert body["data"]["error"] == "cancelled by admin"
    assert run_row.status == "failed"
    assert cancel_attempts == ["hatchet-run-unreachable-1"]


def test_admin_get_datasets_and_estimate_do_not_mutate_existing_golden_v1(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """库里已有 golden-v1 时，GET /datasets 与 POST /runs/estimate 直接读库，不读盘、不改写行。"""
    from app.api.routes import console_eval

    client, db, _dispatched = console_env
    _login(client, "admin", "AdminPass123!")

    db._rows[EvalDataset].append(
        EvalDataset(
            id="golden-v1",
            name="黄金评测集 (golden-v1)",
            version="v1",
            description="仓库内置黄金评测集（100 题，跨粒度区间重叠判据）",
            k=5,
            question_count=100,
            corpus_hash="stalehash000",
            payload_json={"k": 5, "questions": []},
            source="builtin",
            created_by="system",
        )
    )

    def _forbid_disk_read() -> dict[str, str]:
        raise AssertionError("已有 golden-v1 时不应再同步或异步读盘")

    monkeypatch.setattr(console_eval, "_load_eval_corpus", _forbid_disk_read)

    ds_resp = client.get("/console/eval/datasets").json()
    assert ds_resp["code"] == 0
    golden = next(item for item in ds_resp["data"]["items"] if item["id"] == "golden-v1")
    assert golden["question_count"] == 100
    assert golden["corpus_hash"] == "stalehash000"
    assert db._rows[EvalDataset][0].question_count == 100

    est_resp = client.post(
        "/console/eval/runs/estimate",
        json={"dataset_id": "golden-v1", "select": "stage1"},
    ).json()
    assert est_resp["code"] == 0
    assert est_resp["data"]["question_count"] == 100
    assert db._rows[EvalDataset][0].corpus_hash == "stalehash000"


def test_admin_estimate_on_cold_db_is_read_only_and_offloads_disk_io(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """空库调用 POST /console/eval/runs/estimate 必须通过 to_thread 读盘且保持只读不落库。"""
    import asyncio

    client, db, _dispatched = console_env
    _login(client, "admin", "AdminPass123!")

    to_thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def _recording_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _recording_to_thread)

    est_resp = client.post(
        "/console/eval/runs/estimate",
        json={"select": "stage1"},
    ).json()
    assert est_resp["code"] == 0
    assert est_resp["data"]["question_count"] == 201
    assert len(to_thread_calls) >= 1
    assert db._rows[EvalDataset] == [], "estimate 属于 NON_DB_WRITE_ROUTES，不得在空库写入 DB"


def test_admin_cold_seed_golden_v1_uses_to_thread_and_dynamic_description(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """空库首次 GET /datasets 通过 to_thread 读取仓库题库并生成动态题数描述。"""
    import asyncio
    import json
    from pathlib import Path

    client, _db, _dispatched = console_env
    _login(client, "admin", "AdminPass123!")

    repo_questions = json.loads(
        (Path(__file__).resolve().parents[1] / "eval" / "questions.json").read_text(
            encoding="utf-8"
        )
    )
    expected_count = len(repo_questions["questions"])

    to_thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def _recording_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _recording_to_thread)

    ds_resp = client.get("/console/eval/datasets").json()
    assert ds_resp["code"] == 0
    assert len(to_thread_calls) >= 1
    golden = next(item for item in ds_resp["data"]["items"] if item["id"] == "golden-v1")
    assert golden["question_count"] == expected_count
    assert golden["description"] == f"仓库内置黄金评测集（{expected_count} 题，跨粒度区间重叠判据）"


@pytest.mark.asyncio
async def test_sync_builtin_golden_dataset_explicitly_updates_stale_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """显式调用 sync_builtin_golden_dataset(db) 通过 to_thread 同步已过期的 builtin golden-v1 行。"""
    import asyncio
    import json
    from pathlib import Path

    from app.api.routes import console_eval

    repo_questions = json.loads(
        (Path(__file__).resolve().parents[1] / "eval" / "questions.json").read_text(
            encoding="utf-8"
        )
    )
    expected_count = len(repo_questions["questions"])

    rows = {
        EvalDataset: [
            EvalDataset(
                id="golden-v1",
                name="黄金评测集 (golden-v1)",
                version="v1",
                description="仓库内置黄金评测集（100 题，旧版）",
                k=5,
                question_count=100,
                corpus_hash="stalehash000",
                payload_json={"k": 5, "questions": []},
                source="builtin",
                created_by="system",
            )
        ]
    }
    async_db = AsyncRecordingSession(rows=rows)

    to_thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def _recording_to_thread(func: Any, /, *args: Any, **kwargs: Any) -> Any:
        to_thread_calls.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _recording_to_thread)

    synced = await console_eval.sync_builtin_golden_dataset(async_db)
    assert synced is not None
    assert len(to_thread_calls) >= 1
    assert synced.question_count == expected_count
    assert synced.description == f"仓库内置黄金评测集（{expected_count} 题，跨粒度区间重叠判据）"
    assert synced.corpus_hash != "stalehash000"


def test_admin_get_datasets_is_strictly_read_only_and_sync_endpoint_persists_multi_builtin(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /datasets 严格只读不写库（ADR-0024），按注册表暴露就绪内置集；POST /datasets/sync 显式同步落库并按 dataset_id 路由。"""
    import json
    from pathlib import Path

    import app.eval.registry as reg_mod
    from app.eval.registry import BuiltinDatasetSpec

    client, db, eval_recorder = console_env

    # 未登录与非管理员调用 sync 端点 -> 20010 / 20011
    assert client.post("/console/eval/datasets/sync").json()["code"] == 20010
    _login(client, "tenant-user", "UserPass123!")
    assert client.post("/console/eval/datasets/sync").json()["code"] == 20011

    _login(client, "admin", "AdminPass123!")

    # 构造已就绪的 hard-distractor-v1 临时资产并注入只读注册表
    hard_corpus = tmp_path / "corpus_hard"
    hard_corpus.mkdir()
    doc_text = "# 产品规格\n\n## 新版条款\n\n保修期 36 个月。\n"
    (hard_corpus / "spec_v2.md").write_text(doc_text, encoding="utf-8")
    hard_questions = tmp_path / "questions_hard.json"
    hard_questions.write_text(
        json.dumps(
            {
                "k": 5,
                "questions": [
                    {
                        "id": "hq1",
                        "type": "sequential_multihop",
                        "slice": "sequential_multihop",
                        "query": "新版保修期多久？",
                        "relevant": [{"document": "spec_v2", "start": 0, "end": len(doc_text)}],
                    },
                    {
                        "id": "hq2",
                        "type": "no_content",
                        "slice": "negative_guard",
                        "query": "你好啊",
                        "relevant": [],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    golden_spec = reg_mod.BUILTIN_DATASETS["golden-v1"]
    hard_spec = BuiltinDatasetSpec(
        dataset_id="hard-distractor-v1",
        name="高干扰多格式评测集 (hard-distractor-v1)",
        version="v1",
        corpus_dir=Path(hard_corpus),
        questions_path=Path(hard_questions),
        kb_name="企业综合产品、制度与技术运维知识库",
        kb_description="中性企业知识库描述",
        description_template="仓库内置高干扰多格式评测集（{question_count} 题，跨粒度区间重叠与对抗拦截判据）",
        suite_r_cases_path=Path(tmp_path / "suite_r_hard.json"),
    )
    monkeypatch.setattr(
        reg_mod,
        "BUILTIN_DATASETS",
        {"golden-v1": golden_spec, "hard-distractor-v1": hard_spec},
    )

    # 1) 空库 GET /datasets：同时返回两个已就绪内置集，且严格零写库（ADR-0024）
    ds_resp = client.get("/console/eval/datasets").json()
    assert ds_resp["code"] == 0
    ids = {item["id"] for item in ds_resp["data"]["items"]}
    assert {"golden-v1", "hard-distractor-v1"}.issubset(ids)
    assert db._rows[EvalDataset] == [], "GET /console/eval/datasets 必须严格只读，不得写库"

    # 2) POST /datasets/sync：显式同步落库
    sync_resp = client.post("/console/eval/datasets/sync").json()
    assert sync_resp["code"] == 0
    assert sync_resp["data"]["synced_count"] == 2
    assert {row.id for row in db._rows[EvalDataset]} == {"golden-v1", "hard-distractor-v1"}

    # 3) 按 dataset_id=hard-distractor-v1 预估与触发评测
    est = client.post(
        "/console/eval/runs/estimate",
        json={"dataset_id": "hard-distractor-v1", "select": "stage1"},
    ).json()
    assert est["code"] == 0
    assert est["data"]["question_count"] == 2

    trig = client.post(
        "/console/eval/runs",
        json={"dataset_id": "hard-distractor-v1", "select": "stage1"},
    ).json()
    assert trig["code"] == 0
    assert trig["data"]["dataset_id"] == "hard-distractor-v1"
    assert trig["data"]["comparability_key"]["dataset_id"] == "hard-distractor-v1"
    assert len(eval_recorder.calls) == 1


def test_import_eval_dataset_strictly_validates_corpus_ref(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /console/eval/datasets 严格校验 corpus_ref 仅接受已注册且就绪的内置集 ID，并持久化规范 dataset_id。"""
    from pathlib import Path

    import app.eval.registry as reg_mod
    from app.api.routes import console_eval
    from app.core.exceptions import ErrorCode
    from app.eval.registry import BuiltinDatasetSpec

    client, db, _dispatched = console_env
    _login(client, "admin", "AdminPass123!")

    ready_corpus = Path(tmp_path) / "ready_c"
    ready_corpus.mkdir()
    doc_text = "# 标题\n\n合法语料正文。\n"
    (ready_corpus / "doc1.md").write_text(doc_text, encoding="utf-8")
    ready_q = Path(tmp_path) / "ready_q.json"
    ready_q.write_text('{"k": 5, "questions": []}', encoding="utf-8")

    fake_specs = {
        "golden-v1": BuiltinDatasetSpec(
            dataset_id="golden-v1",
            name="黄金集",
            version="v1",
            corpus_dir=ready_corpus,
            questions_path=ready_q,
            kb_name="知识库",
            kb_description="描述",
        ),
        "pending-v1": BuiltinDatasetSpec(
            dataset_id="pending-v1",
            name="未就绪集",
            version="v1",
            corpus_dir=Path(tmp_path) / "missing_dir",
            questions_path=Path(tmp_path) / "missing.json",
            kb_name="知识库",
            kb_description="描述",
        ),
    }
    monkeypatch.setattr(reg_mod, "BUILTIN_DATASETS", fake_specs)
    monkeypatch.setattr(console_eval, "_load_eval_corpus", lambda: {"doc1": doc_text})

    valid_payload = {
        "k": 5,
        "questions": [
            {
                "id": "q1",
                "type": "fact",
                "query": "正文是什么？",
                "relevant": [{"document": "doc1", "start": 0, "end": len(doc_text)}],
            }
        ],
    }

    for bad_ref in (
        "unknown-id",
        "pending-v1",
        "eval/corpus",
        "../etc/passwd",
        "/etc/passwd",
        "   ",
    ):
        resp = client.post(
            "/console/eval/datasets",
            json={
                "id": "ds-reject",
                "name": "非法语料引用",
                "corpus_ref": bad_ref,
                "payload": valid_payload,
            },
        ).json()
        assert resp["code"] == int(ErrorCode.PARAM_ERROR), f"bad_ref={bad_ref!r} 应被拒绝: {resp}"

    ok_resp = client.post(
        "/console/eval/datasets",
        json={
            "id": "ds-canonical",
            "name": "合法语料引用",
            "corpus_ref": "  golden-v1  ",
            "payload": valid_payload,
        },
    ).json()
    assert ok_resp["code"] == 0
    saved = next(r for r in db._rows[EvalDataset] if r.id == "ds-canonical")
    assert saved.validation_stats["corpus_ref"] == "golden-v1"


def test_suite_r_budget_estimate_and_trigger_use_suite_r_question_count(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
) -> None:
    """hard-distractor-v1 触发 Suite R 时按 suite_r_hard.json 的 25 题（而非 130 题）预估预算与初始化进度总数。"""
    client, _db, eval_recorder = console_env
    _login(client, "admin", "AdminPass123!")

    est = client.post(
        "/console/eval/runs/estimate",
        json={
            "dataset_id": "hard-distractor-v1",
            "run_type": "suite_r",
            "conditions": ["A", "B", "C"],
        },
    ).json()
    assert est["code"] == 0
    assert est["data"]["question_count"] == 25
    assert est["data"]["total_llm_calls"] == 75
    assert est["data"]["requires_confirmation"] is False

    trig = client.post(
        "/console/eval/runs",
        json={
            "dataset_id": "hard-distractor-v1",
            "run_type": "suite_r",
            "conditions": ["A", "B", "C"],
            "dry_run": True,
        },
    ).json()
    assert trig["code"] == 0
    assert trig["data"]["budget_estimate"]["question_count"] == 25
    assert trig["data"]["progress"]["total"] == 75
    assert len(eval_recorder.calls) == 1


@pytest.mark.asyncio
async def test_load_builtin_dataset_spec_handles_app_error_and_concurrent_seed_integrity_error(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_load_builtin_dataset_spec 捕获 AppError 不崩溃；并发插入触发 IntegrityError 时通过 savepoint 回滚并重读。"""
    from contextlib import asynccontextmanager
    from pathlib import Path

    from sqlalchemy.exc import IntegrityError

    from app.api.routes import console_eval
    from app.core.exceptions import AppError, ErrorCode
    from app.eval.registry import BuiltinDatasetSpec

    corpus_dir = Path(tmp_path) / "c"
    corpus_dir.mkdir()
    (corpus_dir / "doc1.md").write_text("# 标题\n正文\n", encoding="utf-8")
    q_path = Path(tmp_path) / "q.json"
    q_path.write_text('{"k": 5, "questions": []}', encoding="utf-8")

    bad_spec = BuiltinDatasetSpec(
        dataset_id="bad-parse-v1",
        name="解析失败集",
        version="v1",
        corpus_dir=corpus_dir,
        questions_path=q_path,
        kb_name="KB",
        kb_description="Desc",
    )

    def _raise_app_error(_spec: BuiltinDatasetSpec) -> dict[str, str]:
        raise AppError(ErrorCode.PARAM_ERROR, "模拟文档解析 AppError")

    monkeypatch.setattr(console_eval, "_load_corpus_for_spec", _raise_app_error)
    assert console_eval._load_builtin_dataset_spec(bad_spec) is None

    # 并发 PK 冲突场景：第一次 flush 抛 IntegrityError，子事务回滚后重读出并发写入方已落库的行
    winner_row = EvalDataset(
        id="golden-v1",
        name="并发获胜行",
        version="v1",
        k=5,
        question_count=201,
        corpus_hash="winnerhash",
        payload_json={"k": 5, "questions": []},
        source="builtin",
    )

    class _RacingAsyncSession:
        def __init__(self) -> None:
            self.nested_entered = 0
            self.nested_rolled_back = 0
            self.stored: dict[str, EvalDataset] = {}

        @asynccontextmanager
        async def begin_nested(self):
            self.nested_entered += 1
            try:
                yield self
            except Exception:
                self.nested_rolled_back += 1
                raise

        async def get(self, _model: Any, pk: str) -> Any:
            return self.stored.get(pk)

        def add(self, _obj: Any) -> None:
            return None

        async def flush(self) -> None:
            self.stored["golden-v1"] = winner_row
            raise IntegrityError("INSERT INTO eval_datasets ...", {}, Exception("duplicate key"))

        async def commit(self) -> None:
            return None

    monkeypatch.undo()
    racing_db = _RacingAsyncSession()
    ensured = await console_eval._ensure_builtin_dataset(racing_db, "golden-v1", commit=False)  # type: ignore[arg-type]
    assert ensured is winner_row
    assert racing_db.nested_entered == 1
    assert racing_db.nested_rolled_back == 1

    racing_db2 = _RacingAsyncSession()
    synced = await console_eval.sync_builtin_dataset(racing_db2, "golden-v1", commit=False)  # type: ignore[arg-type]
    assert synced is winner_row
    assert racing_db2.nested_entered == 1
    assert racing_db2.nested_rolled_back == 1


def test_admin_budget_estimate_and_trigger_support_stage7_and_full_0_to_7_ladder(
    console_env: tuple[TestClient, RecordingSession, list[dict[str, Any]]],
) -> None:
    """管理员评测 API 支持 stage7 单阶段与 0-7 / all 全阶梯预估与触发。"""
    from app.services.research_limits import DEFAULT_RESEARCH_LIMITS

    client, db, eval_recorder = console_env
    _login(client, "admin", "AdminPass123!")

    db._rows[EvalDataset].append(
        EvalDataset(
            id="ds-s7",
            name="Stage7 小题库",
            version="v1",
            k=5,
            question_count=10,
            corpus_hash="hashs7",
            payload_json={"k": 5, "questions": []},
            source="custom",
        )
    )

    est_s7 = client.post(
        "/console/eval/runs/estimate",
        json={"dataset_id": "ds-s7", "select": "stage7"},
    ).json()
    assert est_s7["code"] == 0
    assert (
        est_s7["data"]["total_embedding_calls"] == 10 * DEFAULT_RESEARCH_LIMITS.max_total_searches
    )
    assert est_s7["data"]["total_rerank_calls"] == 10 * DEFAULT_RESEARCH_LIMITS.max_total_searches
    assert est_s7["data"]["total_llm_calls"] == 10 * DEFAULT_RESEARCH_LIMITS.max_model_calls

    trig_ladder = client.post(
        "/console/eval/runs",
        json={"dataset_id": "ds-s7", "select": "0-7", "confirm_budget": True},
    ).json()
    assert trig_ladder["code"] == 0
    assert trig_ladder["data"]["run_type"] == "ladder"
    assert trig_ladder["data"]["stages"] == [
        "stage0",
        "stage1",
        "stage2",
        "stage3",
        "stage4",
        "stage5",
        "stage6",
        "stage7",
    ]
    assert len(eval_recorder.calls) == 1


def test_eval_run_model_exposes_nullable_hatchet_run_id_column() -> None:
    col = EvalRun.__table__.c["hatchet_run_id"]
    assert col.nullable is True
    assert col.type.length == 128


def test_trigger_side_evidence_endpoint_dispatches_via_async_hatchet_slot(
    console_env: tuple[TestClient, RecordingSession, Any],
    _offline_dispatch: Any,
) -> None:
    client, _db, _eval_recorder = console_env
    _login(client, "admin", "AdminPass123!")

    resp = client.post("/console/eval/side-evidence?limit=5").json()
    assert resp["code"] == 0
    run_id = resp["data"]["run_id"]
    assert resp["data"]["status"] == "queued"
    assert len(_offline_dispatch.side_evidence.calls) == 1
    dispatched_payload = _offline_dispatch.side_evidence.calls[0]["payload"]
    assert dispatched_payload["run_id"] == run_id
    assert dispatched_payload["limit"] == 5
    assert dispatched_payload["out_dir"].endswith(run_id)
    assert dispatched_payload["tenant_id"] == settings.DEV_TENANT_ID
