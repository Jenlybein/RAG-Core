"""Spec #305 T1（#306）：一套策略签发多把 Key 的控制面边界验收。

覆盖：
- ``GET /console/key-policies``（含 0 Key 空闲策略、租户隔离、管理员无租户拒绝）
- ``POST /console/keys``（互斥校验、复用已有 ``policy_id`` 签发新 Key、跨租户拒绝、审计）
- ``DELETE /console/key-policies/{policy_id}``（空闲可删并记审计、有 Key 引用 20015 拒绝、跨租户 20016）
- ``PATCH /console/key-policies/{policy_id}``（响应与审计包含 ``affected_key_count``）
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core import passwords
from app.core.exceptions import ErrorCode
from app.models.account import Account
from app.models.api_key import ApiKey
from app.models.audit_log import AuditLog
from app.models.key_policy import KeyPolicy
from app.models.plan import PLAN_CODES, PLAN_PRESETS, Plan, plan_row_of
from app.models.tenant import Tenant
from tests.fake_db import MemoryPlanCache, RecordingSession, override_all_db
from tests.support.keys import mint_key
from tests.support.policy import policy_row

ADMIN_ID = "00000000-0000-4000-8000-000000000001"
ALICE_ID = "00000000-0000-4000-8000-000000000002"
BOB_ID = "00000000-0000-4000-8000-000000000003"

ADMIN_PASSWORD = "admin-password"
USER_PASSWORD = "user-password"

TENANT_ALPHA = "tenant_alpha"
TENANT_BETA = "tenant_beta"

POLICY_ALPHA = "policy-alpha"
POLICY_ALPHA_IDLE = "policy-alpha-idle"
POLICY_BETA = "policy-beta"

KEY_ALPHA_1 = "key-alpha-1"
KEY_BETA_1 = "key-beta-1"

_ALPHA_KEY_1 = mint_key(
    key_id=KEY_ALPHA_1, tenant_id=TENANT_ALPHA, policy_id=POLICY_ALPHA, label="alpha-node-1"
)
_BETA_KEY_1 = mint_key(
    key_id=KEY_BETA_1, tenant_id=TENANT_BETA, policy_id=POLICY_BETA, label="beta-node-1"
)

WRITE_HEADERS = {"x-requested-with": "XMLHttpRequest"}


@dataclass(frozen=True)
class _Harness:
    client: TestClient
    db: RecordingSession
    cache: MemoryPlanCache

    def login(self, username: str, password: str) -> Any:
        return self.client.post("/console/login", json={"username": username, "password": password})

    def data(self, response: Any) -> Any:
        body = response.json()
        assert body["code"] == 0, body
        return body["data"]

    def code(self, response: Any) -> int:
        return int(response.json()["code"])

    def audit_entries(self) -> list[AuditLog]:
        return [row for row in self.db.added if isinstance(row, AuditLog)]

    def rows(self, model: type) -> list[Any]:
        return list(self.db._rows.get(model, []))


def _plan_rows() -> list[Plan]:
    rows: list[Plan] = []
    for index, code in enumerate(PLAN_CODES, start=1):
        row = plan_row_of(PLAN_PRESETS[code])
        row.id = index
        rows.append(row)
    return rows


def _account(
    account_id: str,
    username: str,
    password: str,
    *,
    role: str = "user",
    tenant_id: str | None = None,
) -> Account:
    return Account(
        id=account_id,
        tenant_id=tenant_id,
        username=username,
        password_hash=passwords.hash_password(password),
        role=role,
        status="active",
        created_at=datetime(2026, 1, 1, 0, 0, 0),
    )


def _api_key_row(minted: Any) -> ApiKey:
    row = minted.api_key
    row.created_at = datetime(2026, 1, 1, 0, 0, 0)
    return row


@pytest.fixture
def console() -> Any:
    from app.api import console_deps
    from app.main import app

    plans = _plan_rows()

    db = RecordingSession(
        rows={
            Plan: plans,
            Tenant: [
                Tenant(id=TENANT_ALPHA, name="Alpha", plan_id=3, status="active"),
                Tenant(id=TENANT_BETA, name="Beta", plan_id=2, status="active"),
            ],
            Account: [
                _account(ADMIN_ID, "admin", ADMIN_PASSWORD, role="admin", tenant_id=None),
                _account(ALICE_ID, "alice", USER_PASSWORD, role="user", tenant_id=TENANT_ALPHA),
                _account(BOB_ID, "bob", USER_PASSWORD, role="user", tenant_id=TENANT_BETA),
            ],
            KeyPolicy: [
                policy_row(
                    policy_id=POLICY_ALPHA,
                    tenant_id=TENANT_ALPHA,
                    name="alpha-shared",
                    allowed_kb_ids=("kb-a1",),
                    retrieve_qps=10,
                    retrieve_daily=1000,
                ),
                policy_row(
                    policy_id=POLICY_ALPHA_IDLE,
                    tenant_id=TENANT_ALPHA,
                    name="alpha-idle",
                    allowed_kb_ids=("kb-a2",),
                    retrieve_qps=5,
                    retrieve_daily=500,
                ),
                policy_row(
                    policy_id=POLICY_BETA,
                    tenant_id=TENANT_BETA,
                    name="beta-only",
                    allowed_kb_ids=("kb-b1",),
                    retrieve_qps=5,
                    retrieve_daily=500,
                ),
            ],
            ApiKey: [
                _api_key_row(_ALPHA_KEY_1),
                _api_key_row(_BETA_KEY_1),
            ],
        }
    )

    cache = MemoryPlanCache()
    override_all_db(app, db)
    app.dependency_overrides[console_deps.get_plan_cache] = lambda: cache
    try:
        with TestClient(app) as client:
            yield _Harness(client=client, db=db, cache=cache)
    finally:
        app.dependency_overrides.clear()


# ────────────────────────────────────────────── GET /console/key-policies


def test_list_key_policies_returns_all_tenant_policies_including_idle(
    console: _Harness,
) -> None:
    assert console.login("alice", USER_PASSWORD).json()["code"] == 0

    response = console.client.get("/console/key-policies")
    data = console.data(response)

    policies = data["policies"]
    by_id = {item["policy"]["policy_id"]: item for item in policies}
    assert set(by_id.keys()) == {POLICY_ALPHA, POLICY_ALPHA_IDLE}

    active = by_id[POLICY_ALPHA]
    assert active["policy"]["name"] == "alpha-shared"
    assert active["key_count"] == 1
    assert len(active["keys"]) == 1
    key_item = active["keys"][0]
    assert key_item["key_id"] == KEY_ALPHA_1
    assert key_item["label"] == "alpha-node-1"
    assert key_item["key_masked"].endswith(_ALPHA_KEY_1.secret[-5:])
    assert key_item["status"] == "active"
    assert key_item["created_at"] == "2026-01-01T00:00:00+00:00"
    assert key_item["prev_key_expires_at"] is None

    idle = by_id[POLICY_ALPHA_IDLE]
    assert idle["policy"]["name"] == "alpha-idle"
    assert idle["key_count"] == 0
    assert idle["keys"] == []


def test_list_key_policies_rejects_platform_admin_without_tenant(console: _Harness) -> None:
    assert console.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    response = console.client.get("/console/key-policies")
    assert console.code(response) == int(ErrorCode.FORBIDDEN)


# ────────────────────────────────────────────── POST /console/keys (reuse policy_id)


def test_issue_key_reusing_existing_policy_id_succeeds_and_audits(console: _Harness) -> None:
    assert console.login("alice", USER_PASSWORD).json()["code"] == 0
    policy_count_before = len(console.rows(KeyPolicy))

    response = console.client.post(
        "/console/keys",
        json={"label": "alpha-node-2", "policy_id": POLICY_ALPHA},
        headers=WRITE_HEADERS,
    )
    data = console.data(response)

    assert data["label"] == "alpha-node-2"
    assert data["key_plaintext"].startswith("rc_live_")
    assert data["policy"]["policy_id"] == POLICY_ALPHA
    assert data["policy"]["name"] == "alpha-shared"
    assert len(console.rows(KeyPolicy)) == policy_count_before

    entry = console.audit_entries()[-1]
    assert entry.action == "key.issue"
    assert entry.target == f"key:{data['key_id']}"
    assert entry.after_snapshot["reused_policy"] is True
    assert entry.after_snapshot["policy_id"] == POLICY_ALPHA

    listed = console.data(console.client.get("/console/key-policies"))
    alpha_group = next(
        item for item in listed["policies"] if item["policy"]["policy_id"] == POLICY_ALPHA
    )
    assert alpha_group["key_count"] == 2
    assert {k["key_id"] for k in alpha_group["keys"]} == {KEY_ALPHA_1, data["key_id"]}


def test_issue_key_with_cross_tenant_or_missing_policy_id_returns_not_found(
    console: _Harness,
) -> None:
    assert console.login("alice", USER_PASSWORD).json()["code"] == 0
    keys_before = len(console.rows(ApiKey))
    audits_before = len(console.audit_entries())

    for target_policy_id in (POLICY_BETA, "policy-does-not-exist"):
        response = console.client.post(
            "/console/keys",
            json={"label": "bad-reuse", "policy_id": target_policy_id},
            headers=WRITE_HEADERS,
        )
        assert console.code(response) == int(ErrorCode.NOT_FOUND)

    assert len(console.rows(ApiKey)) == keys_before
    assert len(console.audit_entries()) == audits_before


def test_issue_key_requires_exactly_one_of_policy_id_or_policy(console: _Harness) -> None:
    assert console.login("alice", USER_PASSWORD).json()["code"] == 0

    both = console.client.post(
        "/console/keys",
        json={
            "label": "both",
            "policy_id": POLICY_ALPHA,
            "policy": {"retrieve_qps": 5, "retrieve_daily": 100},
        },
        headers=WRITE_HEADERS,
    )
    assert console.code(both) == int(ErrorCode.REQUEST_VALIDATION_ERROR)

    neither = console.client.post(
        "/console/keys",
        json={"label": "neither"},
        headers=WRITE_HEADERS,
    )
    assert console.code(neither) == int(ErrorCode.REQUEST_VALIDATION_ERROR)


# ────────────────────────────────────────────── DELETE /console/key-policies/{id}


def test_delete_idle_key_policy_succeeds_and_audits(console: _Harness) -> None:
    assert console.login("alice", USER_PASSWORD).json()["code"] == 0

    response = console.client.delete(
        f"/console/key-policies/{POLICY_ALPHA_IDLE}", headers=WRITE_HEADERS
    )
    data = console.data(response)

    assert data["policy_id"] == POLICY_ALPHA_IDLE
    assert POLICY_ALPHA_IDLE not in {p.id for p in console.rows(KeyPolicy)}

    entry = console.audit_entries()[-1]
    assert entry.action == "key_policy.delete"
    assert entry.target == f"policy:{POLICY_ALPHA_IDLE}"
    assert entry.before_snapshot["name"] == "alpha-idle"
    assert entry.after_snapshot is None


def test_delete_key_policy_with_bound_keys_is_rejected_with_param_error(
    console: _Harness,
) -> None:
    assert console.login("alice", USER_PASSWORD).json()["code"] == 0
    audits_before = len(console.audit_entries())

    response = console.client.delete(f"/console/key-policies/{POLICY_ALPHA}", headers=WRITE_HEADERS)
    body = response.json()

    assert body["code"] == int(ErrorCode.PARAM_ERROR)
    assert "1 把密钥引用" in body["msg"]
    assert POLICY_ALPHA in {p.id for p in console.rows(KeyPolicy)}
    assert len(console.audit_entries()) == audits_before


def test_delete_cross_tenant_or_missing_key_policy_returns_not_found(
    console: _Harness,
) -> None:
    assert console.login("alice", USER_PASSWORD).json()["code"] == 0

    for target in (POLICY_BETA, "policy-does-not-exist"):
        response = console.client.delete(f"/console/key-policies/{target}", headers=WRITE_HEADERS)
        assert console.code(response) == int(ErrorCode.NOT_FOUND)


# ────────────────────────────────────────────── PATCH /console/key-policies/{id} affected_key_count


def test_patch_key_policy_reports_affected_key_count_in_response_and_audit(
    console: _Harness,
) -> None:
    assert console.login("alice", USER_PASSWORD).json()["code"] == 0

    # 先基于 POLICY_ALPHA 再签发一把 Key，使其绑定 2 把 Key
    console.data(
        console.client.post(
            "/console/keys",
            json={"label": "alpha-node-2", "policy_id": POLICY_ALPHA},
            headers=WRITE_HEADERS,
        )
    )

    response = console.client.patch(
        f"/console/key-policies/{POLICY_ALPHA}",
        json={"retrieve_qps": 15},
        headers=WRITE_HEADERS,
    )
    data = console.data(response)
    assert data["affected_key_count"] == 2

    entry = console.audit_entries()[-1]
    assert entry.action == "key_policy.update"
    assert entry.after_snapshot["affected_key_count"] == 2

    # 空闲策略 patch 返回 affected_key_count == 0
    idle_resp = console.client.patch(
        f"/console/key-policies/{POLICY_ALPHA_IDLE}",
        json={"retrieve_qps": 8},
        headers=WRITE_HEADERS,
    )
    assert console.data(idle_resp)["affected_key_count"] == 0
