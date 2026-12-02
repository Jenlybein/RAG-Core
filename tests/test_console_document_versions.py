"""#177 · 调试台的版本列表与回滚：``/console`` 上的两条接口（第 ② 层，ASGI）。

接缝与 ``tests/test_console_kbs.py`` 同一条：真实应用 + 真实的 ``POST /console/login``
拿到会话 cookie，之后只看统一响应体、审计行与投递。**不另造一套登录流程**——被验的是
「面板身份能列版本、能点一次回滚」，登录只是到达那个身份的方式。

为什么控制面这两条接口还要单独验一遍：数据面那两条（#175 / #176）走 API Key，控制面换的是
**身份的门**，语义必须一字不差。本文件守的是「换门之后没走样」：

* 租户来自**会话**，请求体与路径里没有任何租户字段；跨租户一律「不存在」（20016），
  不返回「无权限」（可区分的拒绝会泄露资源存在性）；
* 列表带稿号 / 状态 / 校验和 / 字符数 / 时间，正文**按需**（``include_content``）；
* 回滚的三种拒绝（处理中 20025 / 稿不存在 20030 / 已是当前稿 20032）与数据面逐字一致，
  业务失败也是 HTTP 200 + ``code``（ADR-0007）；
* 回滚**只投递一次**重建且载荷带目标稿号——它是委托给
  ``document_version_service.rollback_to_version`` 的结果，控制面自己不改指针、
  不写版本行（「禁止另写一套逻辑」这条是票面验收项）；
* 写入口照样要求防跨站头（未登录 20010 / 缺头 20011），读入口不要求。

版本行是**真模型实例**、文档行是与 ``app.models.document.Document`` 同形状的替身：假会话
（``tests/fake_db.RecordingSession``）按 ``select(Model)`` 的等值条件在预置行里筛选，于是
「列出版本」「取某一稿」这些读是真的走了一遍仓储 SQL 形状。两条 ``UPDATE``（当前稿转归档 /
目标稿转当前稿）在替身上不模拟行变化，夹具按**与真实实现相同的语义**就地改内存行——
与 ``test_console_kbs.py`` 对 ``prepare_for_indexing`` 的处理同一个理由。
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core import passwords
from app.core.exceptions import ErrorCode
from app.db.base import now
from app.models.account import Account
from app.models.audit_log import AuditLog
from app.models.document import Document
from app.models.document_version import (
    DOCUMENT_VERSION_ARCHIVED,
    DOCUMENT_VERSION_CURRENT,
    DocumentVersion,
)
from app.models.knowledge_base import KnowledgeBase
from app.models.plan import PLAN_CODES, PLAN_PRESETS, Plan, plan_row_of
from app.models.tenant import Tenant
from app.repositories import document_version_repository
from app.utils.checksum import checksum_of
from app.utils.status import DocumentStatus
from tests.fake_db import MemoryPlanCache, RecordingSession, override_all_db

ADMIN_ID = "00000000-0000-4000-8000-000000000001"
ALICE_ID = "00000000-0000-4000-8000-000000000002"
BOB_ID = "00000000-0000-4000-8000-000000000003"
ADMIN_PASSWORD = "admin-password"
USER_PASSWORD = "user-password"

TENANT_ALPHA = "tenant_alpha"
TENANT_BETA = "tenant_beta"

DOC_ALPHA = "doc-alpha"
DOC_BETA = "doc-beta"

#: 三稿正文：稿号 → 正文。校验和、字符数都从这一份算，不在断言里手抄两遍。
DRAFTS = {
    1: "第一稿：退款流程见附件。",
    2: "第二稿：退款流程见附件，另需工单号。",
    3: "第三稿：退款流程改为线上申请。",
}
CURRENT_DRAFT = 3

VERSIONS_PATH = "/console/documents/{document_id}/versions"
ROLLBACK_PATH = "/console/documents/{document_id}/versions/{version}/rollback"

WRITE_HEADERS = {"x-requested-with": "XMLHttpRequest"}


@dataclass(frozen=True)
class _Harness:
    client: TestClient
    db: RecordingSession
    enqueued: list[dict[str, Any]]

    def login(self, username: str, password: str) -> Any:
        return self.client.post("/console/login", json={"username": username, "password": password})

    def data(self, response: Any) -> Any:
        body = response.json()
        assert body["code"] == 0, body
        return body["data"]

    def audit_entries(self) -> list[AuditLog]:
        return [row for row in self.db.added if isinstance(row, AuditLog)]

    def document(self, document_id: str) -> Any:
        return next(doc for doc in self.db._rows.get(Document, []) if doc.id == document_id)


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


def _doc(
    document_id: str,
    tenant_id: str,
    *,
    current_version: int,
    content: str,
    status: int = DocumentStatus.SUCCESS,
    index_claimed_at: datetime | None = None,
) -> Any:
    """文档行替身：字段形状与 ``app.models.document.Document`` 对齐。

    用 ``SimpleNamespace`` 而不是建 SQLite 表：本票验的是端点的**行为**（码、形状、审计、
    投递），不是数据库本身——版本行的列行为已由 ``test_document_version_repository.py``
    与 ``test_document_version_rollback.py`` 覆盖。
    """

    return SimpleNamespace(
        id=document_id,
        tenant_id=tenant_id,
        kb_id="kb-alpha" if tenant_id == TENANT_ALPHA else "kb-beta",
        title=f"title-{document_id}",
        content=content,
        source_type="text",
        source_file_path=None,
        source_filename=None,
        status=status,
        index_claimed_at=index_claimed_at,
        error_message=None,
        created_at=datetime(2026, 1, 1, 9, 0, 0),
        current_version=current_version,
        pending_version=None,
    )


def _version(
    document_id: str,
    version: int,
    *,
    content: str,
    status: str,
    created_at: datetime,
) -> DocumentVersion:
    return DocumentVersion(
        id=f"{document_id}-v{version}",
        document_id=document_id,
        version=version,
        content=content,
        checksum=checksum_of(content),
        status=status,
        created_at=created_at,
    )


def _world() -> dict[type, list[Any]]:
    """一个够用的世界：两种角色、两个租户、两份文档、Alpha 的三稿。

    版本行按**稿号倒序**摆（``list_by_document`` 的排序在 SQL 里，替身不模拟排序）——
    与真库返回的顺序一致，于是断言里的 ``[3, 2, 1]`` 是在验契约而不是在验巧合。
    """

    documents = [
        _doc(DOC_ALPHA, TENANT_ALPHA, current_version=CURRENT_DRAFT, content=DRAFTS[3]),
        _doc(DOC_BETA, TENANT_BETA, current_version=1, content="Beta 的唯一一稿。"),
    ]
    versions = [
        _version(
            DOC_ALPHA,
            number,
            content=DRAFTS[number],
            status=DOCUMENT_VERSION_CURRENT
            if number == CURRENT_DRAFT
            else DOCUMENT_VERSION_ARCHIVED,
            created_at=datetime(2026, 11, number, 10, 0, 0),
        )
        for number in (3, 2, 1)
    ]
    versions.append(
        _version(
            DOC_BETA,
            1,
            content="Beta 的唯一一稿。",
            status=DOCUMENT_VERSION_CURRENT,
            created_at=datetime(2026, 11, 1, 10, 0, 0),
        )
    )
    return {
        Plan: _plan_rows(),
        Tenant: [
            Tenant(id=TENANT_ALPHA, name="Alpha Corp", plan_id=3, status="active"),
            Tenant(id=TENANT_BETA, name="Beta Corp", plan_id=3, status="active"),
        ],
        Account: [
            _account(ADMIN_ID, "admin", ADMIN_PASSWORD, role="admin"),
            _account(ALICE_ID, "alice", USER_PASSWORD, tenant_id=TENANT_ALPHA),
            _account(BOB_ID, "bob", USER_PASSWORD, tenant_id=TENANT_BETA),
        ],
        Document: documents,
        DocumentVersion: versions,
        KnowledgeBase: [
            KnowledgeBase(
                id="kb-alpha",
                tenant_id=TENANT_ALPHA,
                name="Alpha KB",
                split_strategy="structure",
                allowed_formats=["markdown", "text"],
                settings={"chunk_size": 512, "chunk_overlap": 50, "section_part_max_chars": 2000},
            ),
            KnowledgeBase(
                id="kb-beta",
                tenant_id=TENANT_BETA,
                name="Beta KB",
                split_strategy="structure",
                allowed_formats=["markdown", "text"],
                settings={"chunk_size": 512, "chunk_overlap": 50, "section_part_max_chars": 2000},
            ),
        ],
    }


@pytest.fixture
def versions(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Harness]:
    """真实应用 + 真实登录 + 内存会话；只替换「替身会话答不了的那几件事」。

    被替换的两处：都是 ``UPDATE ... WHERE``（替身不模拟行变化，见模块文档）。业务判定
    （``ensure_versionable`` / ``rollback_to_version`` 的全过程 / 审计写法）全部走真代码。

    曾经还替换 ``count_processing_for_tenant``——那条「同时处理中篇数」配额已随 #218
    删除，替身里也就不再有这个噪声源。
    """

    main = importlib.import_module("app.main")
    console_deps = importlib.import_module("app.api.console_deps")
    dispatch = importlib.import_module("app.services.index_dispatch")

    session = RecordingSession(rows=_world())
    cache = MemoryPlanCache()
    enqueued: list[dict[str, Any]] = []

    def _archive_except(_db: Any, document_id: str, *, keep: int) -> None:
        for row in session._rows.get(DocumentVersion, []):
            if (
                row.document_id == document_id
                and row.version != keep
                and row.status == DOCUMENT_VERSION_CURRENT
            ):
                row.status = DOCUMENT_VERSION_ARCHIVED

    def _mark_current(_db: Any, document_id: str, *, version: int) -> None:
        for row in session._rows.get(DocumentVersion, []):
            if row.document_id == document_id and row.version == version:
                row.status = DOCUMENT_VERSION_CURRENT

    def _enqueue(**kwargs: Any) -> None:
        enqueued.append(kwargs)

    async def _archive_except_async(db: Any, document_id: str, *, keep: int) -> None:
        _archive_except(db, document_id, keep=keep)

    async def _mark_current_async(db: Any, document_id: str, *, version: int) -> None:
        _mark_current(db, document_id, version=version)

    async def _max_version_async(_db: Any, document_id: str) -> int:
        matched = [
            row.version
            for row in session._rows.get(DocumentVersion, [])
            if row.document_id == document_id
        ]
        return max(matched, default=0)

    monkeypatch.setattr(
        document_version_repository, "archive_current_except", _archive_except_async
    )
    monkeypatch.setattr(document_version_repository, "mark_current", _mark_current_async)
    monkeypatch.setattr(document_version_repository, "max_version", _max_version_async)

    # ``rollback_to_version`` 在 ``after_commit`` 回调里用**自己模块绑定的**
    # ``enqueue_document``（函数内 import）：换模块属性就是换它。
    monkeypatch.setattr(dispatch, "enqueue_document", _enqueue)

    main.app.dependency_overrides[console_deps.get_plan_cache] = lambda: cache
    override_all_db(main.app, session)
    try:
        with TestClient(main.app) as client:
            yield _Harness(client=client, db=session, enqueued=enqueued)
    finally:
        main.app.dependency_overrides.clear()


# ─────────────────────────────────────────────────────────────── 列版本


def test_listing_versions_answers_draft_number_status_checksum_char_count_and_time(
    versions: _Harness,
) -> None:
    """列表按稿号倒序，每行五个可核对的事实 + 当前稿指针；正文默认不给。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    body = versions.client.get(VERSIONS_PATH.format(document_id=DOC_ALPHA)).json()

    assert body["code"] == 0, body
    data = body["data"]
    assert data["document_id"] == DOC_ALPHA
    assert data["current_version"] == CURRENT_DRAFT

    items = data["items"]
    assert [item["version"] for item in items] == [3, 2, 1]
    assert [item["status"] for item in items] == ["current", "archived", "archived"]
    assert [item["checksum"] for item in items] == [checksum_of(DRAFTS[n]) for n in (3, 2, 1)]
    assert [item["char_count"] for item in items] == [len(DRAFTS[n]) for n in (3, 2, 1)], (
        "字符数是这一稿正文的长度，不是分词口径的切块窗口"
    )
    assert [item["created_at"] for item in items] == [
        "2026-11-03T10:00:00",
        "2026-11-02T10:00:00",
        "2026-11-01T10:00:00",
    ]
    assert [item["content"] for item in items] == [None, None, None], "正文按需"


def test_the_body_is_only_returned_when_asked_for(versions: _Harness) -> None:
    """``?include_content=true`` 才带正文；其余字段两种情况下逐字相同。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0
    path = VERSIONS_PATH.format(document_id=DOC_ALPHA)

    without = versions.data(versions.client.get(path))["items"]
    with_body = versions.data(versions.client.get(f"{path}?include_content=true"))["items"]

    assert [item["content"] for item in with_body] == [DRAFTS[3], DRAFTS[2], DRAFTS[1]]
    for plain, rich in zip(without, with_body, strict=True):
        assert {key: rich[key] for key in plain if key != "content"} == {
            key: value for key, value in plain.items() if key != "content"
        }


def test_listing_another_tenants_document_is_not_found(versions: _Harness) -> None:
    """跨租户一律「不存在」（20016）：列表也不泄露存在性。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    body = versions.client.get(VERSIONS_PATH.format(document_id=DOC_BETA)).json()

    assert body["code"] == ErrorCode.NOT_FOUND
    assert body["data"] is None


def test_listing_versions_needs_a_console_session(versions: _Harness) -> None:
    """没有会话 cookie 是 20010（该去登录），不是 20016。"""

    body = versions.client.get(VERSIONS_PATH.format(document_id=DOC_ALPHA)).json()

    assert body["code"] == ErrorCode.UNAUTHORIZED


def test_an_admin_without_a_tenant_cannot_list_versions(versions: _Harness) -> None:
    """管理员能登录，但用户面板类的库与文档接口一律 20011（不是掉登录）。"""

    assert versions.login("admin", ADMIN_PASSWORD).json()["code"] == 0

    body = versions.client.get(VERSIONS_PATH.format(document_id=DOC_ALPHA)).json()

    assert body["code"] == ErrorCode.FORBIDDEN


# ─────────────────────────────────────────────────────────────── 回滚


def test_rollback_switches_the_pointer_and_enqueues_exactly_one_rebuild(
    versions: _Harness,
) -> None:
    """一次回滚 = 指针后退 + 版本行翻转 + 文档回到处理中 + **一次**带目标稿号的重建投递。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    response = versions.client.post(
        ROLLBACK_PATH.format(document_id=DOC_ALPHA, version=1), headers=WRITE_HEADERS
    )

    body = response.json()
    assert response.status_code == 200
    assert body["code"] == 0, body
    assert body["data"] == {
        "document_id": DOC_ALPHA,
        "version": 1,
        "previous_version": CURRENT_DRAFT,
        "status": DocumentStatus.QUEUED,
    }

    document = versions.document(DOC_ALPHA)
    assert document.current_version == CURRENT_DRAFT, "零中断回滚：构建完成前旧在线指针保持不动"
    assert document.pending_version == 1
    assert document.content == DRAFTS[3], "构建完成前热路径快照保持旧在线正文"
    assert document.status == DocumentStatus.QUEUED

    # 列表同步暴露 pending_version=1，且当前在线仍为 v3
    data = versions.data(versions.client.get(VERSIONS_PATH.format(document_id=DOC_ALPHA)))
    assert data["current_version"] == CURRENT_DRAFT
    assert data["pending_version"] == 1
    assert [(item["version"], item["status"]) for item in data["items"]] == [
        (3, "current"),
        (2, "archived"),
        (1, "archived"),
    ]

    assert len(versions.enqueued) == 1, "控制面只委托一次，不许自己再投递一遍"
    assert versions.enqueued[0]["document_id"] == DOC_ALPHA
    assert versions.enqueued[0]["tenant_id"] == TENANT_ALPHA
    assert versions.enqueued[0]["doc_version"] == 1, "载荷带目标版本号，Worker 不回读指针"


def test_rollback_leaves_one_audit_entry_with_both_versions(versions: _Harness) -> None:
    """控制面的写接口各写一条账本；回滚记的是「从哪一稿退到哪一稿」。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    assert (
        versions.client.post(
            ROLLBACK_PATH.format(document_id=DOC_ALPHA, version=2), headers=WRITE_HEADERS
        ).json()["code"]
        == 0
    )

    entries = [row for row in versions.audit_entries() if row.action == "doc.rollback"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.actor_id == ALICE_ID
    assert entry.target == f"doc:{DOC_ALPHA}"
    assert entry.before_snapshot["current_version"] == CURRENT_DRAFT
    assert entry.after_snapshot["current_version"] == 2


def test_rolling_back_to_the_current_draft_answers_20032(versions: _Harness) -> None:
    """这一稿已经是当前稿：20032，什么都不写（指针、账本、投递都不动）。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    body = versions.client.post(
        ROLLBACK_PATH.format(document_id=DOC_ALPHA, version=CURRENT_DRAFT),
        headers=WRITE_HEADERS,
    ).json()

    assert body["code"] == ErrorCode.DOCUMENT_VERSION_ALREADY_ACTIVE == 20032
    assert body["data"] == {"version": CURRENT_DRAFT}
    assert versions.document(DOC_ALPHA).current_version == CURRENT_DRAFT
    assert versions.enqueued == []
    assert [row for row in versions.audit_entries() if row.action == "doc.rollback"] == []


def test_rolling_back_a_processing_document_answers_20025(versions: _Harness) -> None:
    """有效处理中的文档不做回滚：此刻切稿会让「哪一稿的切片」变成掷骰子。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0
    document = versions.document(DOC_ALPHA)
    document.status = DocumentStatus.PROCESSING
    document.index_claimed_at = now()

    body = versions.client.post(
        ROLLBACK_PATH.format(document_id=DOC_ALPHA, version=1), headers=WRITE_HEADERS
    ).json()

    assert body["code"] == ErrorCode.DOCUMENT_IS_PROCESSING == 20025
    assert versions.document(DOC_ALPHA).current_version == CURRENT_DRAFT
    assert versions.enqueued == []


def test_rolling_back_to_a_purged_draft_answers_20030(versions: _Harness) -> None:
    """被保留策略清掉的稿次是「这一稿不存在」（20030），**不做墓碑**。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0
    versions.db._rows[DocumentVersion] = [
        row
        for row in versions.db._rows[DocumentVersion]
        if not (row.document_id == DOC_ALPHA and row.version == 1)
    ]

    body = versions.client.post(
        ROLLBACK_PATH.format(document_id=DOC_ALPHA, version=1), headers=WRITE_HEADERS
    ).json()

    assert body["code"] == ErrorCode.DOCUMENT_VERSION_NOT_FOUND == 20030
    assert body["data"] == {"version": 1}
    assert versions.document(DOC_ALPHA).current_version == CURRENT_DRAFT
    assert versions.enqueued == []


def test_rolling_back_another_tenants_document_is_not_found(versions: _Harness) -> None:
    """跨租户一律「不存在」：不返回「无权限」，也不泄露这篇文档有几稿。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    body = versions.client.post(
        ROLLBACK_PATH.format(document_id=DOC_BETA, version=1), headers=WRITE_HEADERS
    ).json()

    assert body["code"] == ErrorCode.NOT_FOUND
    assert versions.document(DOC_BETA).current_version == 1
    assert versions.enqueued == []


def test_rollback_without_the_anti_csrf_header_is_forbidden(versions: _Harness) -> None:
    """写入口要防跨站头：缺了就是 20011，而不是「回滚成功但没人知道是谁点的」。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    body = versions.client.post(ROLLBACK_PATH.format(document_id=DOC_ALPHA, version=1)).json()

    assert body["code"] == ErrorCode.FORBIDDEN
    assert versions.document(DOC_ALPHA).current_version == CURRENT_DRAFT
    assert versions.enqueued == []


def test_rollback_without_a_session_is_unauthorized(versions: _Harness) -> None:
    """没有会话 cookie 是 20010（该去登录），与缺头 / 管理员两档分得清。"""

    body = versions.client.post(
        ROLLBACK_PATH.format(document_id=DOC_ALPHA, version=1), headers=WRITE_HEADERS
    ).json()

    assert body["code"] == ErrorCode.UNAUTHORIZED


# ─────────────────────────────────────────────────────────────── 控制台新建版本 & 删文档清磁盘


def test_console_create_version_accepts_json_text_and_writes_audit(versions: _Harness) -> None:
    """控制面 POST /console/documents/{id}/versions 支持在线编辑正文，零中断入队并写审计。"""

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    body = versions.client.post(
        VERSIONS_PATH.format(document_id=DOC_ALPHA),
        json={"content": "第四版在线编辑后的正文。"},
        headers=WRITE_HEADERS,
    ).json()

    assert body["code"] == 0, body
    assert body["data"]["version"] == 4
    assert body["data"]["previous_version"] == CURRENT_DRAFT
    assert body["data"]["status"] == DocumentStatus.QUEUED

    doc = versions.document(DOC_ALPHA)
    assert doc.current_version == CURRENT_DRAFT
    assert doc.pending_version == 4
    assert doc.status == DocumentStatus.QUEUED

    entries = [row for row in versions.audit_entries() if row.action == "document.version.create"]
    assert len(entries) == 1
    assert entries[0].actor_id == ALICE_ID
    assert entries[0].target == f"doc:{DOC_ALPHA}"
    assert entries[0].after_snapshot["pending_version"] == 4
    assert entries[0].after_snapshot["is_file"] is False


def test_console_create_version_accepts_file_and_enforces_allowed_formats(
    versions: _Harness, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """控制面支持 multipart 文件上传更新文档，同时严格校验知识库 allowed_formats（20028）。"""

    from app.core.config import settings

    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_PATH", str(tmp_path / "uploads"))
    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    # kb-alpha 仅允许 markdown / text -> pdf 必须被 20028 拦截
    rejected = versions.client.post(
        VERSIONS_PATH.format(document_id=DOC_ALPHA),
        files={"file": ("manual.pdf", b"%PDF-1.4 fake", "application/pdf")},
        headers=WRITE_HEADERS,
    ).json()
    assert rejected["code"] == ErrorCode.UNSUPPORTED_DOCUMENT_FORMAT == 20028

    # 允许的 md 文件成功创建 v4 并落盘 .v4.md
    ok_body = versions.client.post(
        VERSIONS_PATH.format(document_id=DOC_ALPHA),
        files={"file": ("manual_v4.md", "# 第四版\n\n新规则。".encode(), "text/markdown")},
        headers=WRITE_HEADERS,
    ).json()
    assert ok_body["code"] == 0, ok_body
    assert ok_body["data"]["version"] == 4
    assert (tmp_path / "uploads" / TENANT_ALPHA / f"{DOC_ALPHA}.v4.md").exists()


def test_console_create_version_rejects_unchanged_processing_csrf_and_unauth(
    versions: _Harness,
) -> None:
    """控制面新建版本守卫：未登录 20010 / 缺防跨站头 20011 / 内容未变 20031 / 处理中 20025。"""

    unauth = versions.client.post(
        VERSIONS_PATH.format(document_id=DOC_ALPHA),
        json={"content": "新正文"},
        headers=WRITE_HEADERS,
    ).json()
    assert unauth["code"] == ErrorCode.UNAUTHORIZED

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0

    no_csrf = versions.client.post(
        VERSIONS_PATH.format(document_id=DOC_ALPHA),
        json={"content": "新正文"},
    ).json()
    assert no_csrf["code"] == ErrorCode.FORBIDDEN

    unchanged = versions.client.post(
        VERSIONS_PATH.format(document_id=DOC_ALPHA),
        json={"content": DRAFTS[3]},
        headers=WRITE_HEADERS,
    ).json()
    assert unchanged["code"] == ErrorCode.DOCUMENT_VERSION_UNCHANGED == 20031

    doc = versions.document(DOC_ALPHA)
    doc.status = DocumentStatus.PROCESSING
    doc.index_claimed_at = now()
    busy = versions.client.post(
        VERSIONS_PATH.format(document_id=DOC_ALPHA),
        json={"content": "全新内容"},
        headers=WRITE_HEADERS,
    ).json()
    assert busy["code"] == ErrorCode.DOCUMENT_IS_PROCESSING == 20025


def test_console_delete_document_removes_all_version_source_files_on_disk(
    versions: _Harness, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """控制台删除文档同步清理磁盘上所有历史 .v<N> 源文件（与数据面删除一致）。"""

    from app.core.config import settings
    from app.services import console_kb_service

    monkeypatch.setattr(settings, "DOCUMENT_STORAGE_PATH", str(tmp_path / "uploads"))
    monkeypatch.setattr(console_kb_service, "build_chunk_stores", lambda *_a, **_k: [])

    storage = tmp_path / "uploads" / TENANT_ALPHA
    storage.mkdir(parents=True, exist_ok=True)
    v1_path = f"{TENANT_ALPHA}/{DOC_ALPHA}.v1.md"
    v3_path = f"{TENANT_ALPHA}/{DOC_ALPHA}.v3.md"
    (tmp_path / "uploads" / v1_path).write_text("v1", encoding="utf-8")
    (tmp_path / "uploads" / v3_path).write_text("v3", encoding="utf-8")

    for row in versions.db._rows[DocumentVersion]:
        if row.document_id == DOC_ALPHA and row.version == 1:
            row.source_file_path = v1_path
        elif row.document_id == DOC_ALPHA and row.version == 3:
            row.source_file_path = v3_path

    assert versions.login("alice", USER_PASSWORD).json()["code"] == 0
    body = versions.client.delete(f"/console/documents/{DOC_ALPHA}", headers=WRITE_HEADERS).json()

    assert body["code"] == 0, body
    assert not (tmp_path / "uploads" / v1_path).exists(), "历史 .v1.md 磁盘文件必须随删除清理"
    assert not (tmp_path / "uploads" / v3_path).exists(), "当前 .v3.md 磁盘文件必须随删除清理"
