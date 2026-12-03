"""管理员注册租户与账号接口（``POST /console/accounts``）ASGI 边界验收（Spec #299 / Ticket #300）。

接缝：真实 FastAPI 应用 + ``TestClient`` + 内存假数据库 ``RecordingSession``。
验证：
- 管理员成功原子创建 Tenant、默认最小权限 KeyPolicy、Account（role=user）与 AuditLog（不含明文密码）；
- 新建账号可立即通过 ``POST /console/login`` 登录；
- 重复 tenant_id、重复 username、未知 plan_code、非法入参、非管理员调用均返回明确业务错误码。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core import passwords
from app.core.exceptions import ErrorCode
from app.models.account import Account
from app.models.audit_log import AuditLog
from app.models.key_policy import KeyPolicy
from app.models.plan import PLAN_CODES, PLAN_PRESETS, Plan, plan_row_of
from app.models.tenant import Tenant
from tests.fake_db import MemoryPlanCache, RecordingSession, override_all_db

ADMIN_ID = "00000000-0000-4000-8000-000000000001"
ALICE_ID = "00000000-0000-4000-8000-000000000002"
ADMIN_PASSWORD = "admin-password-123"
ALICE_PASSWORD = "alice-password-123"
TENANT_ALPHA = "tenant_alpha"

WRITE_HEADERS = {"x-requested-with": "XMLHttpRequest"}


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
    )


@dataclass(frozen=True)
class _Harness:
    client: TestClient
    db: RecordingSession
    cache: MemoryPlanCache

    def login(self, username: str, password: str) -> Any:
        return self.client.post("/console/login", json={"username": username, "password": password})

    def audit_entries(self) -> list[AuditLog]:
        return [row for row in self.db.added if isinstance(row, AuditLog)]


@pytest.fixture
def harness() -> Any:
    from app.api.console_deps import get_plan_cache
    from app.main import app

    db = RecordingSession(
        rows={
            Plan: _plan_rows(),
            Tenant: [Tenant(id=TENANT_ALPHA, name="Alpha Corp", plan_id=1, status="active")],
            Account: [
                _account(ADMIN_ID, "admin", ADMIN_PASSWORD, role="admin"),
                _account(ALICE_ID, "alice", ALICE_PASSWORD, tenant_id=TENANT_ALPHA),
            ],
            KeyPolicy: [],
            AuditLog: [],
        }
    )
    cache = MemoryPlanCache()
    override_all_db(app, db)
    app.dependency_overrides[get_plan_cache] = lambda: cache
    try:
        with TestClient(app) as client:
            yield _Harness(client=client, db=db, cache=cache)
    finally:
        app.dependency_overrides.clear()


def test_admin_can_register_account_and_new_user_can_login(harness: _Harness) -> None:
    assert harness.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    secret_pw = "SuperSecret#2026"
    resp = harness.client.post(
        "/console/accounts",
        headers=WRITE_HEADERS,
        json={
            "tenant_id": "  tenant_acme  ",
            "tenant_name": "  Acme Inc. ",
            "plan_code": "pro",
            "username": "  acme_owner ",
            "password": secret_pw,
        },
    )
    body = resp.json()
    assert resp.status_code == 200, body
    assert body["code"] == 0, body
    data = body["data"]

    assert data["tenant_id"] == "tenant_acme"
    assert data["tenant_name"] == "Acme Inc."
    assert data["username"] == "acme_owner"
    assert data["role"] == "user"
    assert data["status"] == "active"
    assert data["plan_code"] == "pro"
    assert data["plan_name"] == PLAN_PRESETS["pro"].name
    assert data["account_id"]
    assert data["default_policy_id"]

    # DB rows created atomically
    tenants = [row for row in harness.db.added if isinstance(row, Tenant)]
    policies = [row for row in harness.db.added if isinstance(row, KeyPolicy)]
    accounts = [row for row in harness.db.added if isinstance(row, Account)]
    assert len(tenants) == 1 and tenants[0].id == "tenant_acme"
    assert len(policies) == 1 and policies[0].id == data["default_policy_id"]
    assert policies[0].tenant_id == "tenant_acme"
    assert policies[0].retrieve_allowed is True
    assert policies[0].rerank_allowed is False
    assert len(accounts) == 1 and accounts[0].id == data["account_id"]
    assert accounts[0].password_hash != secret_pw

    # Audit log written without plaintext password
    audits = harness.audit_entries()
    assert len(audits) == 1
    audit = audits[0]
    assert audit.actor_id == ADMIN_ID
    assert audit.action == "account.register"
    assert audit.target == f"account:{data['account_id']}"
    assert audit.before_snapshot is None
    assert audit.after_snapshot is not None
    assert audit.after_snapshot["tenant_id"] == "tenant_acme"
    assert audit.after_snapshot["username"] == "acme_owner"
    assert audit.after_snapshot["plan_code"] == "pro"
    assert secret_pw not in str(audit.after_snapshot)
    assert "password" not in str(audit.after_snapshot).lower()

    # New user can immediately log in
    login_resp = harness.login("acme_owner", secret_pw)
    login_body = login_resp.json()
    assert login_body["code"] == 0, login_body
    assert login_body["data"]["account"]["username"] == "acme_owner"
    assert login_body["data"]["tenant"]["tenant_id"] == "tenant_acme"
    assert login_body["data"]["plan"]["code"] == "pro"


def test_register_account_rejects_duplicate_tenant_id(harness: _Harness) -> None:
    assert harness.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    resp = harness.client.post(
        "/console/accounts",
        headers=WRITE_HEADERS,
        json={
            "tenant_id": TENANT_ALPHA,
            "tenant_name": "Duplicate Tenant",
            "plan_code": "free",
            "username": "new_user",
            "password": "ValidPassword123",
        },
    )
    body = resp.json()
    assert body["code"] == int(ErrorCode.PARAM_ERROR), body
    assert harness.audit_entries() == []


def test_register_account_rejects_duplicate_username(harness: _Harness) -> None:
    assert harness.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    resp = harness.client.post(
        "/console/accounts",
        headers=WRITE_HEADERS,
        json={
            "tenant_id": "tenant_brand_new",
            "tenant_name": "Brand New",
            "plan_code": "free",
            "username": "alice",
            "password": "ValidPassword123",
        },
    )
    body = resp.json()
    assert body["code"] == int(ErrorCode.PARAM_ERROR), body
    assert harness.audit_entries() == []


def test_register_account_rejects_unknown_plan_code(harness: _Harness) -> None:
    assert harness.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    resp = harness.client.post(
        "/console/accounts",
        headers=WRITE_HEADERS,
        json={
            "tenant_id": "tenant_brand_new",
            "tenant_name": "Brand New",
            "plan_code": "nonexistent_plan",
            "username": "brand_new_user",
            "password": "ValidPassword123",
        },
    )
    body = resp.json()
    assert body["code"] == int(ErrorCode.PLAN_NOT_FOUND), body
    assert harness.audit_entries() == []


def test_register_account_forbids_non_admin(harness: _Harness) -> None:
    assert harness.login("alice", ALICE_PASSWORD).json()["code"] == 0

    resp = harness.client.post(
        "/console/accounts",
        headers=WRITE_HEADERS,
        json={
            "tenant_id": "tenant_sneaky",
            "tenant_name": "Sneaky Corp",
            "plan_code": "free",
            "username": "sneaky_user",
            "password": "ValidPassword123",
        },
    )
    body = resp.json()
    assert body["code"] == int(ErrorCode.FORBIDDEN), body
    assert harness.audit_entries() == []


@pytest.mark.parametrize(
    "bad_patch",
    [
        {"tenant_id": "Invalid Uppercase"},
        {"tenant_id": "a"},
        {"password": "short"},
        {"username": "x"},
    ],
)
def test_register_account_validates_request_fields(
    harness: _Harness, bad_patch: dict[str, Any]
) -> None:
    assert harness.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    payload: dict[str, Any] = {
        "tenant_id": "tenant_valid",
        "tenant_name": "Valid Corp",
        "plan_code": "free",
        "username": "valid_user",
        "password": "ValidPassword123",
    }
    payload.update(bad_patch)

    resp = harness.client.post("/console/accounts", headers=WRITE_HEADERS, json=payload)
    body = resp.json()
    assert body["code"] == int(ErrorCode.REQUEST_VALIDATION_ERROR), body
