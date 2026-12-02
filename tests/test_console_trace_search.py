"""票 #283：双端检索记录全功能搜索（租户 ``/console/retrieval-traces/recent`` + 管理员只读端点）。

接缝是真实的 ASGI HTTP 边界（``TestClient`` + ``sqlite+aiosqlite`` 真 SQL 执行 + 真实 ``POST /console/login``），
离线跑完所有 SQL 过滤、排序、真分页、命中集汇总、关联富化（Key 名 / 知识库名 / 租户名 / 评分与备注）、
历史 ``endpoint IS NULL`` 保留、跨租户隔离以及管理员只读瀑布端点。
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core import passwords
from app.core.config import settings
from app.observability import emit_retrieval_trace, set_trace_sink
from app.observability.jsonl_sink import JsonlTraceSink
from app.observability.stage_timing import (
    STAGE_FUSION,
    STAGE_RERANK,
    STAGE_VECTOR_RECALL,
    StageSpan,
)
from app.services.trace_identity import trace_id_for
from tests.fake_db import MemoryPlanCache

LOGIN_PATH = "/console/login"
TENANT_RECENT_PATH = "/console/retrieval-traces/recent"
ADMIN_RECENT_PATH = "/console/admin/retrieval-traces/recent"
ADMIN_WATERFALL_PATH = "/console/admin/retrieval-traces/{log_id}/waterfall"

ADMIN_PASSWORD = "admin-password"
USER_PASSWORD = "user-password"

TENANT_ALPHA = "tenant_alpha"
TENANT_BETA = "tenant_beta"

KEY_ALPHA_1 = "key-alpha-1"
KEY_ALPHA_2 = "key-alpha-2"
KEY_BETA_1 = "key-beta-1"

KB_ALPHA_DOCS = "kb-alpha-docs"
KB_ALPHA_FAQ = "kb-alpha-faq"
KB_BETA_DOCS = "kb-beta-docs"

LOG_A1 = "aaaa1111-1111-4111-8111-111111111111"
LOG_A2 = "aaaa2222-2222-4222-8222-222222222222"
LOG_A3 = "aaaa3333-3333-4333-8333-333333333333"
LOG_A4 = "aaaa4444-4444-4444-8444-444444444444"
LOG_A5 = "aaaa5555-5555-4555-8555-555555555555"
LOG_A_INDEX = "aaaa9999-9999-4999-8999-999999999999"
LOG_B1 = "bbbb1111-1111-4111-8111-111111111111"
LOG_MISSING = "99999999-9999-4999-8999-999999999999"

SCHEMA_DDLS = (
    """
    CREATE TABLE plans (
        id INTEGER PRIMARY KEY,
        code VARCHAR(32) NOT NULL UNIQUE,
        name VARCHAR(64) NOT NULL,
        retrieve_allowed BOOLEAN NOT NULL DEFAULT 1,
        rewrite_allowed BOOLEAN NOT NULL DEFAULT 1,
        decompose_allowed BOOLEAN NOT NULL DEFAULT 1,
        research_allowed BOOLEAN NOT NULL DEFAULT 1,
        rerank_allowed BOOLEAN NOT NULL DEFAULT 1,
        retrieve_qps INTEGER NOT NULL DEFAULT 10,
        retrieve_daily INTEGER NOT NULL DEFAULT 1000,
        rerank_qps INTEGER NOT NULL DEFAULT 10,
        rerank_daily INTEGER NOT NULL DEFAULT 1000,
        llm_qps INTEGER NOT NULL DEFAULT 10,
        llm_daily INTEGER NOT NULL DEFAULT 1000,
        max_top_k INTEGER NOT NULL DEFAULT 20,
        max_kb INTEGER NOT NULL DEFAULT 20,
        max_kb_per_retrieve INTEGER NOT NULL DEFAULT 10,
        max_documents_per_kb INTEGER NOT NULL DEFAULT 1000,
        max_tokens_per_kb INTEGER NOT NULL DEFAULT 1000000,
        chunk_daily_tokens INTEGER NOT NULL DEFAULT 1000000,
        updated_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE tenants (
        id VARCHAR(64) PRIMARY KEY,
        name VARCHAR(128) NOT NULL,
        plan_id INTEGER NOT NULL,
        status VARCHAR(32) NOT NULL DEFAULT 'active',
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE accounts (
        id VARCHAR(36) PRIMARY KEY,
        tenant_id VARCHAR(64),
        username VARCHAR(64) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        role VARCHAR(16) NOT NULL,
        status VARCHAR(32) NOT NULL DEFAULT 'active',
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE sessions (
        id VARCHAR(64) PRIMARY KEY,
        account_id VARCHAR(36) NOT NULL,
        expires_at DATETIME NOT NULL,
        created_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE api_keys (
        id VARCHAR(36) PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL,
        policy_id VARCHAR(36) NOT NULL,
        key_hash VARCHAR(255) NOT NULL,
        key_tail VARCHAR(16) NOT NULL,
        label VARCHAR(128),
        status VARCHAR(32) NOT NULL DEFAULT 'active',
        last_used_at DATETIME,
        created_at DATETIME NOT NULL,
        prev_key_hash VARCHAR(255),
        prev_key_tail VARCHAR(16),
        prev_key_expires_at DATETIME,
        rotated_at DATETIME
    )
    """,
    """
    CREATE TABLE knowledge_bases (
        id VARCHAR(36) PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL,
        name VARCHAR(255) NOT NULL,
        description TEXT,
        split_strategy VARCHAR(32) NOT NULL,
        allowed_formats TEXT NOT NULL,
        settings TEXT NOT NULL,
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE usage_events (
        id VARCHAR(36) PRIMARY KEY,
        tenant_id VARCHAR(64) NOT NULL,
        trace_id VARCHAR(32) NOT NULL UNIQUE,
        key_id VARCHAR(36),
        endpoint VARCHAR(24),
        code INTEGER,
        meter_r INTEGER NOT NULL DEFAULT 0,
        meter_rr INTEGER NOT NULL DEFAULT 0,
        meter_chunk INTEGER NOT NULL DEFAULT 0,
        meter_llm INTEGER NOT NULL DEFAULT 0,
        kb_ids TEXT NOT NULL DEFAULT '[]',
        index_generations TEXT DEFAULT '{}',
        doc_versions TEXT DEFAULT '{}',
        chunk_ids TEXT NOT NULL DEFAULT '[]',
        missing_generation_documents INTEGER NOT NULL DEFAULT 0,
        top_k INTEGER NOT NULL DEFAULT 5,
        latency_ms INTEGER NOT NULL DEFAULT 0,
        degraded_reason VARCHAR(64),
        empty_reason VARCHAR(32),
        created_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE retrieval_feedback (
        id VARCHAR(36) PRIMARY KEY,
        log_id VARCHAR(36) NOT NULL UNIQUE,
        tenant_id VARCHAR(64) NOT NULL,
        score INTEGER NOT NULL,
        comment VARCHAR(512),
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL
    )
    """,
)


@dataclass
class _FakeRemoteReader:
    stages: dict[str, list[StageSpan]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def __call__(self, trace_id: str) -> list[StageSpan]:
        self.calls.append(trace_id)
        return self.stages.get(trace_id, [])


@dataclass(frozen=True)
class _Harness:
    client: TestClient
    reader: _FakeRemoteReader
    jsonl_dir: Path

    def login(self, username: str, password: str) -> Any:
        return self.client.post(LOGIN_PATH, json={"username": username, "password": password})


def _seed_world(db_path: Path) -> None:
    sync_engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        with sync_engine.begin() as conn:
            for ddl in SCHEMA_DDLS:
                conn.execute(text(ddl))

            now_str = "2026-12-01 00:00:00"
            conn.execute(
                text("INSERT INTO plans (id, code, name, updated_at) VALUES (1, 'max', 'Max', :t)"),
                {"t": now_str},
            )
            conn.execute(
                text(
                    "INSERT INTO tenants (id, name, plan_id, status, created_at, updated_at) VALUES "
                    "(:a, 'Alpha Corp', 1, 'active', :t, :t), "
                    "(:b, 'Beta Labs', 1, 'active', :t, :t)"
                ),
                {"a": TENANT_ALPHA, "b": TENANT_BETA, "t": now_str},
            )
            admin_hash = passwords.hash_password(ADMIN_PASSWORD)
            user_hash = passwords.hash_password(USER_PASSWORD)
            conn.execute(
                text(
                    "INSERT INTO accounts (id, tenant_id, username, password_hash, role, status, created_at, updated_at) VALUES "
                    "('acc-admin', NULL, 'admin', :ah, 'admin', 'active', :t, :t), "
                    "('acc-alice', :a, 'alice', :uh, 'user', 'active', :t, :t), "
                    "('acc-bob', :b, 'bob', :uh, 'user', 'active', :t, :t)"
                ),
                {
                    "ah": admin_hash,
                    "uh": user_hash,
                    "a": TENANT_ALPHA,
                    "b": TENANT_BETA,
                    "t": now_str,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO api_keys (id, tenant_id, policy_id, key_hash, key_tail, label, status, created_at) VALUES "
                    "(:k1, :a, 'pol-1', 'h', '11111', '生产客服', 'active', :t), "
                    "(:k2, :a, 'pol-2', 'h', '22222', '内网助手', 'active', :t), "
                    "(:k3, :b, 'pol-3', 'h', '33333', 'Beta 应用', 'active', :t)"
                ),
                {
                    "k1": KEY_ALPHA_1,
                    "k2": KEY_ALPHA_2,
                    "k3": KEY_BETA_1,
                    "a": TENANT_ALPHA,
                    "b": TENANT_BETA,
                    "t": now_str,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO knowledge_bases (id, tenant_id, name, split_strategy, allowed_formats, settings, created_at, updated_at) VALUES "
                    "(:kb1, :a, '产品手册', 'structure', '[\"markdown\"]', '{}', :t, :t), "
                    "(:kb2, :a, '常见问答', 'size', '[\"markdown\"]', '{}', :t, :t), "
                    "(:kb3, :b, 'Beta 知识库', 'structure', '[\"markdown\"]', '{}', :t, :t)"
                ),
                {
                    "kb1": KB_ALPHA_DOCS,
                    "kb2": KB_ALPHA_FAQ,
                    "kb3": KB_BETA_DOCS,
                    "a": TENANT_ALPHA,
                    "b": TENANT_BETA,
                    "t": now_str,
                },
            )

            events = [
                # A1: 正常 retrieve，高分 5★，含 doc_versions / index_generations / meters
                {
                    "id": LOG_A1,
                    "tenant_id": TENANT_ALPHA,
                    "trace_id": trace_id_for(LOG_A1),
                    "key_id": KEY_ALPHA_1,
                    "endpoint": "retrieve",
                    "code": 0,
                    "meter_r": 1,
                    "meter_rr": 1,
                    "meter_llm": 0,
                    "kb_ids": f'["{KB_ALPHA_DOCS}", "{KB_ALPHA_FAQ}"]',
                    "index_generations": '{"doc-1": 3}',
                    "doc_versions": '{"doc-1": 2}',
                    "chunk_ids": '["c1", "c2", "c3"]',
                    "top_k": 5,
                    "latency_ms": 180,
                    "degraded_reason": None,
                    "empty_reason": None,
                    "created_at": "2026-12-02 08:00:00",
                },
                # A2: 业务错误（code=20014 额度耗尽），rewrite，低分 1★ + 备注
                {
                    "id": LOG_A2,
                    "tenant_id": TENANT_ALPHA,
                    "trace_id": trace_id_for(LOG_A2),
                    "key_id": KEY_ALPHA_2,
                    "endpoint": "rewrite",
                    "code": 20014,
                    "meter_r": 0,
                    "meter_rr": 0,
                    "meter_llm": 1,
                    "kb_ids": f'["{KB_ALPHA_DOCS}"]',
                    "index_generations": "{}",
                    "doc_versions": "{}",
                    "chunk_ids": "[]",
                    "top_k": 5,
                    "latency_ms": 1500,
                    "degraded_reason": None,
                    "empty_reason": None,
                    "created_at": "2026-12-02 09:00:00",
                },
                # A3: 降级 research，慢查询 3200ms，低分 2★ + 备注含英文大写
                {
                    "id": LOG_A3,
                    "tenant_id": TENANT_ALPHA,
                    "trace_id": trace_id_for(LOG_A3),
                    "key_id": KEY_ALPHA_1,
                    "endpoint": "research",
                    "code": 0,
                    "meter_r": 3,
                    "meter_rr": 2,
                    "meter_llm": 4,
                    "kb_ids": f'["{KB_ALPHA_FAQ}"]',
                    "index_generations": '{"doc-2": 1}',
                    "doc_versions": '{"doc-2": 1}',
                    "chunk_ids": '["c9"]',
                    "top_k": 8,
                    "latency_ms": 3200,
                    "degraded_reason": "keyword search failed",
                    "empty_reason": None,
                    "created_at": "2026-12-02 10:00:00",
                },
                # A4: 空结果 decompose，未评分
                {
                    "id": LOG_A4,
                    "tenant_id": TENANT_ALPHA,
                    "trace_id": trace_id_for(LOG_A4),
                    "key_id": KEY_ALPHA_2,
                    "endpoint": "decompose",
                    "code": 0,
                    "meter_r": 2,
                    "meter_rr": 0,
                    "meter_llm": 1,
                    "kb_ids": f'["{KB_ALPHA_FAQ}"]',
                    "index_generations": "{}",
                    "doc_versions": "{}",
                    "chunk_ids": "[]",
                    "top_k": 5,
                    "latency_ms": 420,
                    "degraded_reason": None,
                    "empty_reason": "no_chunks_matched",
                    "created_at": "2026-12-02 11:00:00",
                },
                # A5: 历史行 endpoint=NULL, code=NULL（必须保留，不算 error，不算 abnormal）
                {
                    "id": LOG_A5,
                    "tenant_id": TENANT_ALPHA,
                    "trace_id": trace_id_for(LOG_A5),
                    "key_id": None,
                    "endpoint": None,
                    "code": None,
                    "meter_r": 0,
                    "meter_rr": 0,
                    "meter_llm": 0,
                    "kb_ids": f'["{KB_ALPHA_DOCS}"]',
                    "index_generations": "{}",
                    "doc_versions": "{}",
                    "chunk_ids": '["c-legacy"]',
                    "top_k": 5,
                    "latency_ms": 250,
                    "degraded_reason": None,
                    "empty_reason": None,
                    "created_at": "2026-11-25 12:00:00",
                },
                # A_INDEX: 切片计量行 endpoint='index'（必须被过滤）
                {
                    "id": LOG_A_INDEX,
                    "tenant_id": TENANT_ALPHA,
                    "trace_id": trace_id_for(LOG_A_INDEX),
                    "key_id": None,
                    "endpoint": "index",
                    "code": 0,
                    "meter_r": 0,
                    "meter_rr": 0,
                    "meter_llm": 0,
                    "kb_ids": "[]",
                    "index_generations": "{}",
                    "doc_versions": "{}",
                    "chunk_ids": "[]",
                    "top_k": 0,
                    "latency_ms": 0,
                    "degraded_reason": None,
                    "empty_reason": None,
                    "created_at": "2026-12-02 12:00:00",
                },
                # B1: Beta 租户记录（租户 Alpha 永远看不到，管理员看得到）
                {
                    "id": LOG_B1,
                    "tenant_id": TENANT_BETA,
                    "trace_id": trace_id_for(LOG_B1),
                    "key_id": KEY_BETA_1,
                    "endpoint": "retrieve",
                    "code": 50003,
                    "meter_r": 1,
                    "meter_rr": 0,
                    "meter_llm": 0,
                    "kb_ids": f'["{KB_BETA_DOCS}"]',
                    "index_generations": "{}",
                    "doc_versions": "{}",
                    "chunk_ids": "[]",
                    "top_k": 5,
                    "latency_ms": 950,
                    "degraded_reason": None,
                    "empty_reason": None,
                    "created_at": "2026-12-02 11:30:00",
                },
            ]
            for ev in events:
                conn.execute(
                    text(
                        "INSERT INTO usage_events "
                        "(id, tenant_id, trace_id, key_id, endpoint, code, meter_r, meter_rr, meter_llm, "
                        "kb_ids, index_generations, doc_versions, chunk_ids, top_k, latency_ms, "
                        "degraded_reason, empty_reason, created_at) VALUES "
                        "(:id, :tenant_id, :trace_id, :key_id, :endpoint, :code, :meter_r, :meter_rr, :meter_llm, "
                        ":kb_ids, :index_generations, :doc_versions, :chunk_ids, :top_k, :latency_ms, "
                        ":degraded_reason, :empty_reason, :created_at)"
                    ),
                    ev,
                )

            conn.execute(
                text(
                    "INSERT INTO retrieval_feedback (id, log_id, tenant_id, score, comment, created_at, updated_at) VALUES "
                    "('fb-1', :a1, :ta, 5, '答案非常准确', :t, :t), "
                    "('fb-2', :a2, :ta, 1, '额度超限导致失败', :t, :t), "
                    "('fb-3', :a3, :ta, 2, 'Missing Keyword Hit in Research', :t, :t), "
                    "('fb-4', :b1, :tb, 1, 'Beta 故障备注', :t, :t)"
                ),
                {
                    "a1": LOG_A1,
                    "a2": LOG_A2,
                    "a3": LOG_A3,
                    "b1": LOG_B1,
                    "ta": TENANT_ALPHA,
                    "tb": TENANT_BETA,
                    "t": now_str,
                },
            )
    finally:
        sync_engine.dispose()


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Harness]:
    db_path = tmp_path / "trace_search.db"
    _seed_world(db_path)

    jsonl_dir = tmp_path / "jsonl"
    monkeypatch.setattr(settings, "TRACE_JSONL_DIR", str(jsonl_dir))
    monkeypatch.setattr(settings, "TRACE_JSONL_RETENTION_DAYS", 7)
    monkeypatch.setattr(settings, "TRACE_SINK", "jsonl")

    main = importlib.import_module("app.main")
    async_session_mod = importlib.import_module("app.db.async_session")
    console_deps = importlib.import_module("app.api.console_deps")

    url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    async def _db() -> Any:
        engine = create_async_engine(url)
        try:
            async with AsyncSession(engine) as session:
                yield session
        finally:
            await engine.dispose()

    cache = MemoryPlanCache()
    reader = _FakeRemoteReader()

    main.app.dependency_overrides[async_session_mod.get_async_db] = _db
    main.app.dependency_overrides[console_deps.get_plan_cache] = lambda: cache
    main.app.dependency_overrides[console_deps.get_langfuse_reader] = lambda: reader
    try:
        with TestClient(main.app) as client:
            yield _Harness(client=client, reader=reader, jsonl_dir=jsonl_dir)
    finally:
        main.app.dependency_overrides.clear()


# ────────────────────────────────────────────────────────── 租户全功能搜索


def test_tenant_recent_returns_enriched_fields_summary_and_keeps_null_endpoint(
    harness: _Harness,
) -> None:
    assert harness.login("alice", USER_PASSWORD).json()["code"] == 0

    body = harness.client.get(TENANT_RECENT_PATH).json()
    assert body["code"] == 0
    data = body["data"]

    # Alpha 共 5 条有效检索（含 endpoint=NULL 的 A5，排除 endpoint='index' 与 Beta 的 B1）。
    assert data["total"] == 5
    assert data["page"] == 1
    assert data["page_size"] == 20
    assert data["limit"] == 20
    assert [item["log_id"] for item in data["items"]] == [
        LOG_A4,
        LOG_A3,
        LOG_A2,
        LOG_A1,
        LOG_A5,
    ]
    assert data["summary"] == {
        "total": 5,
        "abnormal_count": 3,  # A2(error) + A3(degraded) + A4(empty)
        "rated_count": 3,  # A1 + A2 + A3
        "avg_latency_ms": round((180 + 1500 + 3200 + 420 + 250) / 5),
    }

    by_id = {item["log_id"]: item for item in data["items"]}
    a1 = by_id[LOG_A1]
    assert a1["created_at"] == "2026-12-02T08:00:00Z"
    assert a1["endpoint"] == "retrieve"
    assert a1["code"] == 0
    assert a1["key_id"] == KEY_ALPHA_1
    assert a1["key_label"] == "生产客服"
    assert a1["kb_ids"] == [KB_ALPHA_DOCS, KB_ALPHA_FAQ]
    assert a1["kb_names"] == ["产品手册", "常见问答"]
    assert a1["kb_count"] == 2
    assert a1["top_k"] == 5
    assert a1["hit_count"] == 3
    assert a1["score"] == 5
    assert a1["comment"] == "答案非常准确"
    assert a1["doc_versions"] == {"doc-1": 2}
    assert a1["index_generations"] == {"doc-1": 3}
    assert a1["meter_r"] == 1
    assert a1["meter_rr"] == 1
    assert a1["meter_llm"] == 0
    # ADR-0021：绝不出现查询原文键。
    assert "query" not in a1


def test_tenant_recent_supports_q_matching_trace_id_log_id_and_comment(
    harness: _Harness,
) -> None:
    assert harness.login("alice", USER_PASSWORD).json()["code"] == 0

    # trace_id 前缀
    trace_prefix = trace_id_for(LOG_A2)[:10]
    r1 = harness.client.get(TENANT_RECENT_PATH, params={"q": trace_prefix}).json()["data"]
    assert [item["log_id"] for item in r1["items"]] == [LOG_A2]

    # log_id 前缀
    r2 = harness.client.get(TENANT_RECENT_PATH, params={"q": "aaaa4444"}).json()["data"]
    assert [item["log_id"] for item in r2["items"]] == [LOG_A4]

    # comment 大小写不敏感模糊匹配（不能命中其他租户的备注）
    r3 = harness.client.get(TENANT_RECENT_PATH, params={"q": "keyword hit"}).json()["data"]
    assert [item["log_id"] for item in r3["items"]] == [LOG_A3]

    r_beta_comment = harness.client.get(TENANT_RECENT_PATH, params={"q": "Beta 故障"}).json()[
        "data"
    ]
    assert r_beta_comment["items"] == []
    assert r_beta_comment["total"] == 0


def test_tenant_recent_filters_by_endpoint_outcome_code_kb_key_rating_time_and_latency(
    harness: _Harness,
) -> None:
    assert harness.login("alice", USER_PASSWORD).json()["code"] == 0

    def ids(**params: Any) -> list[str]:
        body = harness.client.get(TENANT_RECENT_PATH, params=params).json()
        assert body["code"] == 0, body
        return [item["log_id"] for item in body["data"]["items"]]

    assert ids(endpoint="research") == [LOG_A3]
    assert ids(outcome="ok") == [LOG_A1, LOG_A5]
    assert ids(outcome="error") == [LOG_A2]
    assert ids(outcome="degraded") == [LOG_A3]
    assert ids(outcome="empty") == [LOG_A4]
    assert ids(outcome="abnormal") == [LOG_A4, LOG_A3, LOG_A2]
    assert ids(code=20014) == [LOG_A2]
    assert ids(kb_id=KB_ALPHA_DOCS) == [LOG_A2, LOG_A1, LOG_A5]
    assert ids(kb_id=KB_ALPHA_FAQ) == [LOG_A4, LOG_A3, LOG_A1]
    assert ids(key_id=KEY_ALPHA_2) == [LOG_A4, LOG_A2]
    assert ids(rating="rated") == [LOG_A3, LOG_A2, LOG_A1]
    assert ids(rating="unrated") == [LOG_A4, LOG_A5]
    assert ids(rating="low") == [LOG_A3, LOG_A2]
    assert ids(rating="5") == [LOG_A1]
    assert ids(min_latency_ms=1000) == [LOG_A3, LOG_A2]
    assert ids(since="2026-12-02T08:30:00Z", until="2026-12-02T10:30:00Z") == [LOG_A3, LOG_A2]


def test_tenant_recent_sort_pagination_and_limit_backward_compat(harness: _Harness) -> None:
    assert harness.login("alice", USER_PASSWORD).json()["code"] == 0

    # 按最慢排序
    slow = harness.client.get(TENANT_RECENT_PATH, params={"sort": "latency_desc"}).json()["data"]
    assert [item["log_id"] for item in slow["items"]] == [LOG_A3, LOG_A2, LOG_A4, LOG_A5, LOG_A1]

    # 按最低分排序（未评分排最后）
    low_score = harness.client.get(TENANT_RECENT_PATH, params={"sort": "score_asc"}).json()["data"]
    assert [item["log_id"] for item in low_score["items"][:3]] == [LOG_A2, LOG_A3, LOG_A1]
    assert set(item["log_id"] for item in low_score["items"][3:]) == {LOG_A4, LOG_A5}

    # 真分页
    p2 = harness.client.get(TENANT_RECENT_PATH, params={"page": 2, "page_size": 2}).json()["data"]
    assert p2["total"] == 5
    assert p2["page"] == 2
    assert p2["page_size"] == 2
    assert [item["log_id"] for item in p2["items"]] == [LOG_A2, LOG_A1]
    # summary 统计的是整个命中集（5 条），不是当前页（2 条）
    assert p2["summary"]["total"] == 5

    # 旧参数 limit=2 向后兼容
    legacy = harness.client.get(TENANT_RECENT_PATH, params={"limit": 2}).json()["data"]
    assert legacy["limit"] == 2
    assert legacy["page_size"] == 2
    assert len(legacy["items"]) == 2


# ────────────────────────────────────────────────────────── 管理员只读端点


def test_admin_recent_lists_all_tenants_and_filters_by_tenant_id(harness: _Harness) -> None:
    assert harness.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    all_data = harness.client.get(ADMIN_RECENT_PATH).json()["data"]
    assert all_data["total"] == 6  # Alpha 5 + Beta 1（仍排除 index）
    by_id = {item["log_id"]: item for item in all_data["items"]}
    assert by_id[LOG_B1]["tenant_id"] == TENANT_BETA
    assert by_id[LOG_B1]["tenant_name"] == "Beta Labs"
    assert by_id[LOG_B1]["code"] == 50003
    assert by_id[LOG_A1]["tenant_id"] == TENANT_ALPHA
    assert by_id[LOG_A1]["tenant_name"] == "Alpha Corp"

    beta_only = harness.client.get(
        ADMIN_RECENT_PATH, params={"tenant_id": TENANT_BETA, "outcome": "error"}
    ).json()["data"]
    assert beta_only["total"] == 1
    assert [item["log_id"] for item in beta_only["items"]] == [LOG_B1]
    assert beta_only["summary"]["abnormal_count"] == 1


def test_admin_waterfall_reads_any_tenant_and_returns_20016_for_missing(
    harness: _Harness,
) -> None:
    set_trace_sink(JsonlTraceSink(str(harness.jsonl_dir), retention_days=7))
    emit_retrieval_trace(
        trace_id=trace_id_for(LOG_B1),
        spans=[
            StageSpan(STAGE_VECTOR_RECALL, 30.0),
            StageSpan(STAGE_FUSION, 2.0),
            StageSpan(STAGE_RERANK, 45.0),
        ],
        attributes={"mode": "hybrid"},
    )

    assert harness.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    ok_body = harness.client.get(ADMIN_WATERFALL_PATH.format(log_id=LOG_B1)).json()
    assert ok_body["code"] == 0
    assert ok_body["data"]["log_id"] == LOG_B1
    assert ok_body["data"]["source"] == "jsonl"
    assert [s["name"] for s in ok_body["data"]["stages"]] == [
        STAGE_VECTOR_RECALL,
        STAGE_FUSION,
        STAGE_RERANK,
    ]

    missing_body = harness.client.get(ADMIN_WATERFALL_PATH.format(log_id=LOG_MISSING)).json()
    assert missing_body["code"] == 20016
    assert missing_body["data"] is None


def test_tenant_account_is_rejected_20011_on_admin_trace_endpoints(harness: _Harness) -> None:
    assert harness.login("alice", USER_PASSWORD).json()["code"] == 0

    r_list = harness.client.get(ADMIN_RECENT_PATH).json()
    assert r_list["code"] == 20011
    assert r_list["data"] is None

    r_wf = harness.client.get(ADMIN_WATERFALL_PATH.format(log_id=LOG_A1)).json()
    assert r_wf["code"] == 20011
    assert r_wf["data"] is None


def test_unauthenticated_is_rejected_20010_on_admin_trace_endpoints(harness: _Harness) -> None:
    r_list = harness.client.get(ADMIN_RECENT_PATH).json()
    assert r_list["code"] == 20010

    r_wf = harness.client.get(ADMIN_WATERFALL_PATH.format(log_id=LOG_A1)).json()
    assert r_wf["code"] == 20010
