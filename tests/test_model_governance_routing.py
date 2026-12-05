"""三层模型治理与业务场景路由验收（凭证池 → 模型角色 → 业务场景路由）。

接缝：
1. 控制面 HTTP API（``/console/model-configs``、``/console/model-roles``、``/console/model-routing``）；
2. 运行时装配入口（``app.providers.llm.get_llm_provider(scene=...)``）。
"""

from __future__ import annotations

import asyncio
import importlib
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core import passwords
from app.core.runtime_settings_cache import reset_settings_cache, set_settings_cache
from app.db.session_factory import set_async_session_factory
from app.models.account import Account
from app.models.audit_log import AuditLog
from app.models.model_config import ModelConfig
from app.models.plan import PLAN_CODES, PLAN_PRESETS, Plan, plan_row_of
from app.models.runtime_setting import RuntimeSetting
from app.providers.llm import get_llm_provider, reset_llm_provider_cache, set_role_resolver
from app.services import model_config_service, runtime_settings
from tests.fake_db import AsyncRecordingSession, MemoryPlanCache, RecordingSession, override_all_db

ADMIN_ID = "00000000-0000-4000-8000-000000000091"
ADMIN_PASSWORD = "admin-password"
WRITE_HEADERS = {"x-requested-with": "XMLHttpRequest"}
SEEDED_AT = datetime(2026, 2, 1, 8, 0, 0)


class _MemorySettingsCache:
    def __init__(self) -> None:
        self.payload: dict[str, Any] | None = None

    def get(self) -> dict[str, Any] | None:
        return None if self.payload is None else dict(self.payload)

    def set(self, overrides: dict[str, Any]) -> None:
        self.payload = dict(overrides)

    def delete(self) -> None:
        self.payload = None

    async def adelete(self) -> None:
        self.payload = None


def _seed_world() -> dict[type, list[Any]]:
    plans = []
    for idx, code in enumerate(PLAN_CODES, start=1):
        row = plan_row_of(PLAN_PRESETS[code])
        row.id = idx
        plans.append(row)
    admin = Account(
        id=ADMIN_ID,
        username="admin",
        password_hash=passwords.hash_password(ADMIN_PASSWORD),
        role="admin",
        tenant_id=None,
        status="active",
        created_at=SEEDED_AT,
        updated_at=SEEDED_AT,
    )
    return {
        Plan: plans,
        Account: [admin],
        ModelConfig: [],
        RuntimeSetting: [],
        AuditLog: [],
    }


@pytest.fixture()
def admin_client():
    main = importlib.import_module("app.main")
    console_deps = importlib.import_module("app.api.console_deps")

    runtime_settings.reset_runtime_state()
    db = RecordingSession(rows=_seed_world())
    cache = _MemorySettingsCache()
    plan_cache = MemoryPlanCache()
    set_settings_cache(cache)
    runtime_settings.set_session_factory(lambda: db)
    set_async_session_factory(lambda: AsyncRecordingSession(rows=db._rows))
    reset_llm_provider_cache()
    set_role_resolver(model_config_service.role_endpoint)
    override_all_db(main.app, db)
    main.app.dependency_overrides[console_deps.get_runtime_settings_cache] = lambda: cache
    main.app.dependency_overrides[console_deps.get_plan_cache] = lambda: plan_cache

    try:
        with TestClient(main.app) as client:
            resp = client.post(
                "/console/login",
                json={"username": "admin", "password": ADMIN_PASSWORD},
            )
            assert resp.status_code == 200, resp.text
            yield client, db
    finally:
        main.app.dependency_overrides.clear()
        set_role_resolver(None)
        reset_llm_provider_cache()
        runtime_settings.reset_runtime_state()
        runtime_settings.set_session_factory(None)
        set_async_session_factory(None)
        reset_settings_cache()


def test_three_layer_model_governance_and_scene_routing_e2e(admin_client) -> None:
    client, _ = admin_client

    # 1. 创建两条模型凭证配置
    c1 = client.post(
        "/console/model-configs",
        headers=WRITE_HEADERS,
        json={
            "label": "Fast DeepSeek",
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-fast-12345678",
        },
    )
    assert c1.status_code == 200, c1.text
    cfg_fast_id = c1.json()["data"]["id"]

    c2 = client.post(
        "/console/model-configs",
        headers=WRITE_HEADERS,
        json={
            "label": "Strong OpenAI",
            "provider": "openai",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o",
            "api_key": "sk-strong-87654321",
        },
    )
    assert c2.status_code == 200, c2.text
    cfg_strong_id = c2.json()["data"]["id"]

    # 2. 内置 default 角色不可删除
    del_default = client.delete("/console/model-roles/default", headers=WRITE_HEADERS)
    assert del_default.json()["code"] == 20015

    # 3. 绑定 default -> cfg_strong，并创建 fast / judge 两个角色同时指向 cfg_fast
    r_def = client.patch(
        "/console/model-roles/default",
        headers=WRITE_HEADERS,
        json={"config_id": cfg_strong_id},
    )
    assert r_def.status_code == 200
    assert r_def.json()["data"]["config_id"] == cfg_strong_id

    r_fast = client.post(
        "/console/model-roles",
        headers=WRITE_HEADERS,
        json={"name": "fast", "config_id": cfg_fast_id},
    )
    assert r_fast.status_code == 200
    assert r_fast.json()["data"]["name"] == "fast"

    r_judge = client.post(
        "/console/model-roles",
        headers=WRITE_HEADERS,
        json={"name": "judge", "config_id": cfg_fast_id},
    )
    assert r_judge.status_code == 200

    # 多个角色共享同一配置时，列表正确呈现且删除配置被阻断
    listing = client.get("/console/model-configs").json()["data"]
    assert listing["roles"] == ["default", "fast", "judge"]
    fast_cfg_row = next(item for item in listing["items"] if item["id"] == cfg_fast_id)
    assert fast_cfg_row["roles"] == ["fast", "judge"]

    blocked_cfg_del = client.delete(f"/console/model-configs/{cfg_fast_id}", headers=WRITE_HEADERS)
    assert blocked_cfg_del.json()["code"] == 20015

    # 4. 配置业务场景路由：query_rewrite -> fast，ragas_eval -> judge；其余跟随 default
    routing = client.put(
        "/console/model-routing",
        headers=WRITE_HEADERS,
        json={"routes": {"query_rewrite": "fast", "ragas_eval": "judge"}},
    )
    assert routing.status_code == 200
    scenes = {s["scene"]: s for s in routing.json()["data"]["scenes"]}
    assert scenes["query_rewrite"]["effective_role"] == "fast"
    assert scenes["query_rewrite"]["model"] == "deepseek-chat"
    assert scenes["ragas_eval"]["effective_role"] == "judge"
    assert scenes["ragas_eval"]["model"] == "deepseek-chat"
    assert scenes["research"]["role"] == ""
    assert scenes["research"]["effective_role"] == "default"
    assert scenes["research"]["model"] == "gpt-4o"

    # 5. 被场景引用的角色不可删除
    blocked_role_del = client.delete("/console/model-roles/fast", headers=WRITE_HEADERS)
    assert blocked_role_del.json()["code"] == 20015
    assert "query_rewrite" in blocked_role_del.json()["msg"]

    # 6. 运行时热解析：query_rewrite 走 fast(deepseek-chat)，research 回落 default(gpt-4o)
    async def _resolve_models() -> tuple[str, str]:
        p_rewrite = await get_llm_provider(scene="query_rewrite")
        p_research = await get_llm_provider(scene="research")
        return getattr(p_rewrite, "model_name", ""), getattr(p_research, "model_name", "")

    m_rewrite, m_research = asyncio.run(_resolve_models())
    assert m_rewrite == "deepseek-chat"
    assert m_research == "gpt-4o"

    # 7. 解除场景引用后可正常删除自定义角色
    clear_route = client.put(
        "/console/model-routing",
        headers=WRITE_HEADERS,
        json={"routes": {"query_rewrite": ""}},
    )
    assert clear_route.status_code == 200
    ok_role_del = client.delete("/console/model-roles/fast", headers=WRITE_HEADERS)
    assert ok_role_del.status_code == 200
    assert ok_role_del.json()["data"]["deleted"] is True
