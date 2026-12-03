"""文档索引 Hatchet 原生异步任务：离线验收（无引擎、无网络、无 PostgreSQL）。

三个接缝：
  * ``IndexingService.index_existing_document`` —— Worker 流水线：CAS 抢占后立刻
    提交（两段事务），purge → 写入 → SUCCESS 在同一段事务里；切块器 / embedding /
    存储全部可注入，测试不碰网络。
  * ``app.tasks.indexing.index_document_task`` —— Hatchet 原生 ``async def`` 任务：
    按 ``input.tenant_id`` 的 ``GROUP_ROUND_ROBIN`` 并发限流声明、重试白名单与退避策略、
    失败留痕与 20036 中文容量文案、SSE 事件发布、``request_id`` 关联与两条固定日志名。
  * ``app.tasks.indexing._is_retryable`` —— 可重试判定的真值表。

离线执行直接走 Hatchet SDK 内建的 ``index_document_task.aio_mock_run(...)``，不启动
外部 Hatchet 引擎；会话工厂与仓储换为异步内存替身。
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hatchet_sdk import NonRetryableError
import pytest
from structlog.contextvars import clear_contextvars, get_contextvars
from structlog.testing import capture_logs

from app import hatchet_app
from app.core.config import settings
from app.core.exceptions import AppError, ErrorCode
from app.db.base import now
from app.providers.parsers.base import ParsedDocument
from app.repositories import document_repository
from app.services import console_events, indexing_service
from app.services.indexing_service import INDEXING_FAILED_MESSAGE, IndexingService
from app.tasks import indexing as tasks
from app.tasks.indexing import IndexDocumentInput, _is_retryable, index_document_task
from app.utils.status import DocumentStatus
from app.utils.text_splitter import SplitPiece
from tests.fake_db import ZERO_COUNT

DOC_ID = "doc-1"
TENANT_ID = "tenant_demo"
KB_ID = "kb-1"
PARSE_FAILURE_TEXT = "SECRET-EXCEPTION-TEXT"
SKIPPED_MESSAGE = "indexing skipped, another worker owns it"
INDEXED_MESSAGE = "document indexed"
FAILED_MESSAGE = "document indexing failed"


# --------------------------------------------------------------------------- 替身


class _WriteResult:
    """写语句的结果替身：只回答 ``rowcount``（语句确实发出去了 = 1 行）。

    状态回写（#212）改成了执行一条 ``UPDATE``，它的返回值就是「真的写了」的证据。
    离线替身**不模拟写语句对行的效果**（与 ``tests/fake_db`` 同一条口径），所以这里能
    回答的只有「发出去了一行」；**库里那几行到底变成什么**由真库用例
    ``tests/test_integration_indexing_lease.py`` 断言。
    """

    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class _FakeSession:
    """最小**异步**会话替身：只记录 commit / rollback / close，不碰数据库。"""

    def __init__(self, calls: list[str] | None = None) -> None:
        self.info: dict[str, Any] = {}
        self.calls = calls if calls is not None else []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        #: ``add`` 进来的行（首个版本行，#175）。真会话里 ``add`` 是同步的。
        self.added: list[Any] = []
        #: 发出去的**写**语句（字面量绑定，便于断言「写的是哪个状态」）。
        self.statements: list[str] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.commits += 1
        self.calls.append("commit")

    async def rollback(self) -> None:
        self.rollbacks += 1
        self.calls.append("rollback")

    async def flush(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True

    async def get(self, _model: Any, _ident: Any) -> Any:
        """点查一行回 ``None``：替身里没有租户行（#220 的容量判据要读它）。

        为什么不再直接抛断言：容量判据（``indexing_service._plan_of``）走
        ``tenant_repository.get_by_id_async`` → ``db.get``，而这条缝**没有**仓储替身
        （租户读取本来就直连会话）。回 ``None`` 的效果是「这个租户查不到」，索引服务对此
        的口径是按最保守的一档（free）判——替身环境因此也不会因为「容量默认无限」而漏掉
        一条真实会被拒的路径。
        """

        return None

    async def execute(self, statement: Any) -> Any:
        """读查询由仓储替身接管；写语句记下原文并回「写了一行」。

        状态回写与释放租约现在是**语句**而不是改属性（#212 / #213），于是这条缝上能看见
        「写语句发出去了、写的是哪个状态」，看不见的只有「库里那行的值」——后者一律走
        真库用例。
        """

        verb = (
            str(statement).lstrip().split(maxsplit=1)[0].upper() if str(statement).strip() else ""
        )
        if verb in {"INSERT", "UPDATE", "DELETE"}:
            sql = str(statement.compile(compile_kwargs={"literal_binds": True}))
            self.statements.append(sql)
            self.calls.append("update:documents.status" if "status=" in sql else "update:documents")
            return _WriteResult(rowcount=1)
        return ZERO_COUNT


class _RecordingStore:
    """记录 purge / add 的向量存储替身；名字进调用顺序，便于断言先删后写。"""

    def __init__(self, calls: list[str], name: str = "main") -> None:
        self.calls = calls
        self.name = name
        self.deleted: list[str] = []
        self.tenant_ids: list[str] = []
        self.written: list[list[dict[str, Any]]] = []

    async def delete_by_document_id(
        self,
        _db: Any,
        document_id: str,
        *,
        tenant_id: str,
        doc_version: int | None = None,
        generation: int | None = None,
    ) -> None:
        self.calls.append(f"purge:{self.name}")
        self.deleted.append(document_id)
        self.tenant_ids.append(tenant_id)

    async def add_chunks(self, _db: Any, chunks: list[dict[str, Any]]) -> None:
        self.calls.append(f"add:{self.name}")
        self.written.append(chunks)

    async def similarity_search(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        raise AssertionError("索引链路不应调用检索")


class _RecordingEmbeddings:
    """记录收到的文本与返回的向量。"""

    def __init__(self, calls: list[str], vectors: list[list[float]]) -> None:
        self.calls = calls
        self.vectors = vectors
        self.texts: list[str] = []

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        self.calls.append("embed")
        self.texts.extend(texts)
        return self.vectors

    async def embed_query(self, _query: str) -> list[float]:
        raise AssertionError("索引链路不应调用单条查询向量化")


class _StubSplitter:
    def __init__(self, pieces: list[SplitPiece]) -> None:
        self.pieces = pieces

    def split(self, _text: str) -> list[SplitPiece]:
        return self.pieces


def _document() -> SimpleNamespace:
    return SimpleNamespace(
        id=DOC_ID,
        tenant_id=TENANT_ID,
        kb_id=KB_ID,
        title="Demo",
        current_version=1,
        status=DocumentStatus.PROCESSING,
        source_type="markdown",
        content="",
        source_file_path=None,
        source_filename=None,
        error_message=None,
        index_claimed_at=None,
    )


def _patch_service_environment(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[str],
    *,
    pieces: list[SplitPiece],
    vectors: list[list[float]],
    claimed: bool = True,
    document: Any | None = None,
    stores: list[_RecordingStore] | None = None,
    parsed_content: str | None = None,
    patch_parse: bool = True,
) -> SimpleNamespace:
    """把仓储、解析入口与三个可注入依赖换成离线替身，返回被测装配。

    ``parsed_content`` 非空时，解析替身返回这段**字面**正文（不跟随文档行）——正文
    回写要用它当独立真值：断言里那份文本来自规格，不是从被测代码算出来的。

    ``patch_parse=False`` 保留**真的**解析入口（#182）：重解析要证明的是「读的是哪一份
    字节」，把那一步也换成替身就只剩「有人调过它」，什么字节被读到反而验不了。
    """

    doc = document if document is not None else _document()
    if stores is None:
        stores = [_RecordingStore(calls)]
    embeddings = _RecordingEmbeddings(calls, vectors)
    claim_calls: list[dict[str, Any]] = []
    parse_calls: list[tuple[str, bool]] = []

    async def _get_by_id(_db: Any, _document_id: str) -> Any:
        calls.append("get_by_id")
        return doc

    async def _try_claim(_db: Any, _document_id: str, **kwargs: Any) -> Any:
        calls.append("claim")
        claim_calls.append(kwargs)
        # 抢到回**租约令牌**（#213）；抢不到回 None。
        return now() if claimed else None

    async def _holds_index_claim(*_args: Any, **_kwargs: Any) -> bool:
        # 令牌核对的**判定**只认真库（行锁 + 库里那个时间戳）：这里的替身回答不了
        # 「库里现在是谁的租约」，所以固定放行，由
        # ``tests/test_integration_indexing_lease.py`` 用两条连接验真正的 fencing。
        calls.append("fence")
        return True

    def _prepare(target: Any, *, reparse: bool = False) -> ParsedDocument:
        calls.append("parse")
        parse_calls.append((target.content, reparse))
        content = parsed_content if parsed_content is not None else (target.content or "raw text")
        return ParsedDocument(content=content, source_type="markdown")

    monkeypatch.setattr(document_repository, "get_by_id", _get_by_id)
    monkeypatch.setattr(document_repository, "try_claim_for_indexing_async", _try_claim)
    monkeypatch.setattr(document_repository, "holds_index_claim_async", _holds_index_claim)
    if patch_parse:
        monkeypatch.setattr(indexing_service, "prepare_document_content", _prepare)

    # 心跳用**独立会话**（#225）：与流水线会话分开。分开之后这条用例同时钉住两件事——
    # 心跳真的写了一次、而它**没有**经过流水线会话（Tx2 的提交次数因此不变）。
    heartbeat_sessions: list[_FakeSession] = []

    def _heartbeat_session() -> _FakeSession:
        session = _FakeSession(calls)
        heartbeat_sessions.append(session)
        return session

    service = IndexingService(
        splitter=_StubSplitter(pieces),
        embeddings=embeddings,
        stores=stores,
        heartbeat_session_factory=_heartbeat_session,
    )
    return SimpleNamespace(
        service=service,
        session=_FakeSession(calls),
        heartbeat_sessions=heartbeat_sessions,
        document=doc,
        stores=stores,
        embeddings=embeddings,
        claim_calls=claim_calls,
        parse_calls=parse_calls,
    )


# --------------------------------------------------------- IndexingService 流水线


def test_service_indexes_document_through_claim_purge_write_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """抢占提交 → 解析 / 向量化 → 先删后写 → SUCCESS，全部按契约顺序发生。"""

    calls: list[str] = []
    pieces = [
        SplitPiece(text="first piece", metadata={"heading_path": "Intro", "section_id": "s1"}),
        SplitPiece(text="second piece", metadata={"heading_path": "Intro", "section_id": "s1"}),
    ]
    env = _patch_service_environment(
        monkeypatch, calls, pieces=pieces, vectors=[[0.1, 0.2], [0.3, 0.4]]
    )

    with capture_logs() as logs:
        count = asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    assert count == 2
    assert calls == [
        "get_by_id",
        "claim",
        "commit",  # Tx1：抢占后立刻提交，不把 embedding 包在行锁里
        "parse",
        # 心跳（#225）：解析是最长的静默段，先证明「我还活着」——只刷心跳，不动令牌。
        "update:documents",
        "commit",
        "update:documents",  # 嵌入前再续一次（节说明构造也可能几十秒）
        "commit",
        "embed",
        "fence",  # Tx2 开头核对租约令牌（#213），在 purge 之前
        "purge:main",
        "add:main",
        # 正文 token 数（#220）：容量判据的计量，与状态同一笔 Tx2 写。
        "update:documents",
        # 索引指针推进（现场九·第二步）：这一篇的「当前代」推到刚写的那一代，并记下这一代
        # 用的设置指纹。**必须在状态回写之前、同一笔 Tx2 里**——分开写会出现「切片第 3 代、
        # 文档还指着第 2 代」的中间态，而那段窗口里这篇在检索里对齐不上任何一个代。
        "update:documents",
        "update:documents.status",  # 状态回写是一条 UPDATE 语句（#212）
        "commit",  # Tx2：purge + 写入 + 计量 + 状态一次性提交
    ]
    assert env.session.commits == 2, "抢占一段 + 写入一段（心跳走独立会话）"
    assert env.session.rollbacks == 0
    assert env.claim_calls == [{"tenant_id": TENANT_ID, "allow_success": False}], (
        "Worker 是唯一抢租约的一方，且迟到重复投递不得重新抢占 SUCCESS"
    )
    # **状态断言只在真库上做**：这条缝的替身不模拟写语句对行的效果，它只能证明「写了
    # status=1 的那条 UPDATE 发出去了」；库里的值由
    # ``tests/test_integration_indexing_lease.py`` 断言。
    assert "status=1" in env.session.statements[-1], "Tx2 里发出去的是「成功」那条回写"

    written = env.stores[0].written[0]
    assert [chunk["meta"]["index"] for chunk in written] == [0, 1]
    assert all(chunk["meta"]["title"] == "Demo" for chunk in written)
    assert all(chunk["meta"]["source_type"] == "markdown" for chunk in written)
    assert written[0]["meta"]["heading_path"] == "Intro", "切块器的 provenance 必须保留"
    assert written[0]["content"] == "first piece"
    assert written[0]["embedding"] == [0.1, 0.2]
    assert written[0]["document_id"] == DOC_ID
    assert written[0]["tenant_id"] == TENANT_ID
    assert written[0]["kb_id"] == KB_ID
    assert written[0]["id"]

    indexed = [entry for entry in logs if entry.get("event") == INDEXED_MESSAGE]
    assert len(indexed) == 1
    assert indexed[0]["document_id"] == DOC_ID
    assert indexed[0]["tenant_id"] == TENANT_ID
    assert indexed[0]["kb_id"] == KB_ID
    assert indexed[0]["chunk_count"] == 2


PARSED_TEXT = "# 退款政策\n\n签收后 7 天内可申请无理由退款。\n"
REPARSED_TEXT = "# 退款政策（2026 修订）\n\n签收后 15 天内可申请无理由退款。\n"


def _commit_snapshots(env: SimpleNamespace) -> list[str]:
    """每次 ``commit`` 前拍一张「文档行里的正文」，返回该列表（按时间顺序）。

    这是「正文回写落在写入那笔事务里」的可观察形状：Tx1（抢占）提交时正文还是空的，
    Tx2（purge + 写入 + 状态）提交时才带着回写后的正文。正文若单独提交或提交之后才写，
    这张快照就会露出第三种形状。
    """

    snapshots: list[str] = []
    original_commit = env.session.commit

    async def _commit() -> None:
        snapshots.append(env.document.content)
        await original_commit()

    env.session.commit = _commit
    return snapshots


def test_service_writes_the_parsed_content_back_to_the_document_in_the_write_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文件上传的文档：解析成功后正文写回文档行，且与 purge / 写入 / 状态同在一笔事务。"""

    calls: list[str] = []
    pieces = [SplitPiece(text="first piece", metadata={"heading_path": "Intro"})]
    env = _patch_service_environment(
        monkeypatch,
        calls,
        pieces=pieces,
        vectors=[[0.1]],
        parsed_content=PARSED_TEXT,
    )
    snapshots = _commit_snapshots(env)

    count = asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    assert count == 1
    assert env.document.content == PARSED_TEXT, "文档行里存的就是解析器输出的全文"
    assert snapshots == ["", PARSED_TEXT], (
        "Tx1 抢占时正文仍是空的；Tx2 与切片、状态一起提交回写后的正文"
    )


class _FailingStore(_RecordingStore):
    """写入阶段就炸的存储替身：purge 成功、add 失败（Tx2 的一半）。"""

    async def add_chunks(self, _db: Any, chunks: list[dict[str, Any]]) -> None:
        self.calls.append(f"add:{self.name}")
        raise RuntimeError("vector store write failed")


def test_service_does_not_commit_content_when_the_write_transaction_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """写入失败：正文与切片一起没有提交（只提交了抢占那一次），状态仍是处理中。

    「不留半份」在 Worker 这一层的可观察形状是**提交次数**：Tx2 的任何一步失败都
    不该留下一次已经落库的正文/状态，整笔撤销由任务体负责。
    """

    calls: list[str] = []
    pieces = [SplitPiece(text="first piece", metadata={"heading_path": "Intro"})]
    env = _patch_service_environment(
        monkeypatch,
        calls,
        pieces=pieces,
        vectors=[[0.1]],
        parsed_content=PARSED_TEXT,
        stores=[_FailingStore(calls)],
    )
    snapshots = _commit_snapshots(env)

    with pytest.raises(RuntimeError, match="vector store write failed"):
        asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    assert env.session.commits == 1, "只有抢占那一笔提交；失败的那一笔一次都没提交"
    assert snapshots == [""], "回写后的正文从未被提交过"
    assert env.document.status == DocumentStatus.PROCESSING, "状态回写也没发生"


def test_service_overwrites_the_stored_content_when_reparse_is_requested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """带「重解析」的重建：重新解析的全文覆盖库内正文（选择位真的传给了解析入口）。"""

    calls: list[str] = []
    pieces = [SplitPiece(text="first piece", metadata={"heading_path": "Intro"})]
    document = _document()
    document.content = "旧正文（2025 版）"
    env = _patch_service_environment(
        monkeypatch,
        calls,
        pieces=pieces,
        vectors=[[0.1]],
        document=document,
        parsed_content=REPARSED_TEXT,
    )

    asyncio.run(env.service.index_existing_document(env.session, DOC_ID, reparse=True))

    assert env.parse_calls == [("旧正文（2025 版）", True)], "reparse 必须原样传到解析入口"
    assert env.document.content == REPARSED_TEXT, "重解析的产物覆盖库内正文"


def test_service_purges_every_store_before_writing_any(monkeypatch: pytest.MonkeyPatch) -> None:
    """purge 遍历存储列表：两个存储都先删完，才开始写。"""

    calls: list[str] = []
    pieces = [SplitPiece(text="only piece", metadata={"heading_path": "Intro"})]
    env = _patch_service_environment(
        monkeypatch,
        calls,
        pieces=pieces,
        vectors=[[0.1]],
        stores=[_RecordingStore(calls, "a"), _RecordingStore(calls, "b")],
    )

    asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    store_calls = [call for call in calls if call.startswith(("purge:", "add:"))]
    assert store_calls == ["purge:a", "purge:b", "add:a", "add:b"]
    assert env.stores[0].deleted == [DOC_ID]
    assert env.stores[1].deleted == [DOC_ID]
    assert env.stores[0].tenant_ids == [TENANT_ID]
    assert env.stores[1].tenant_ids == [TENANT_ID]
    assert env.stores[0].written[0][0]["content"] == "only piece"
    assert env.stores[1].written[0][0]["content"] == "only piece"


def test_service_skips_when_another_worker_owns_the_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CAS 抢不到：返回 0、不向量化、不删写，并留下 skip 日志。"""

    calls: list[str] = []
    pieces = [SplitPiece(text="piece", metadata={"heading_path": "Intro"})]
    env = _patch_service_environment(
        monkeypatch, calls, pieces=pieces, vectors=[[0.1]], claimed=False
    )

    with capture_logs() as logs:
        count = asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    assert count == 0
    assert calls == ["get_by_id", "claim", "commit"]
    assert env.embeddings.texts == [], "抢不到就绝不调用 embedding"
    assert env.stores[0].deleted == []
    assert env.stores[0].written == []

    skipped = [entry for entry in logs if entry.get("event") == SKIPPED_MESSAGE]
    assert len(skipped) == 1
    assert skipped[0]["document_id"] == DOC_ID
    assert skipped[0]["tenant_id"] == TENANT_ID
    assert skipped[0]["kb_id"] == KB_ID


def test_service_rejects_missing_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """文档不存在 → AppError(NOT_FOUND)，既不抢占也不写任何东西。"""

    calls: list[str] = []
    env = _patch_service_environment(
        monkeypatch, calls, pieces=[SplitPiece(text="p")], vectors=[[0.1]], document=None
    )

    async def _missing(_db: Any, _id: str) -> None:
        return None

    monkeypatch.setattr(indexing_service.document_repository, "get_by_id", _missing)

    with pytest.raises(AppError) as excinfo:
        asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    assert excinfo.value.code == ErrorCode.NOT_FOUND
    assert calls == []
    assert env.session.commits == 0


def test_service_rejects_empty_pieces_before_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    """切块结果为空 → DOCUMENT_CONTENT_EMPTY，且不向量化、不删写。"""

    calls: list[str] = []
    env = _patch_service_environment(monkeypatch, calls, pieces=[], vectors=[])

    with pytest.raises(AppError) as excinfo:
        asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    assert excinfo.value.code == ErrorCode.DOCUMENT_CONTENT_EMPTY
    assert calls == [
        "get_by_id",
        "claim",
        "commit",
        "parse",
        # 解析完先续一次心跳（#225）。
        "update:documents",
        "commit",
    ]
    assert env.stores[0].deleted == []


def test_service_rejects_embedding_count_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """向量数量与切片数量不一致是硬错误：直接抛 ValueError，不写入半成品。"""

    calls: list[str] = []
    pieces = [
        SplitPiece(text="first piece", metadata={"heading_path": "Intro"}),
        SplitPiece(text="second piece", metadata={"heading_path": "Intro"}),
    ]
    env = _patch_service_environment(monkeypatch, calls, pieces=pieces, vectors=[[0.1]])

    with pytest.raises(ValueError, match="embedding count mismatch"):
        asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    assert "purge:main" not in calls
    assert "add:main" not in calls
    assert env.session.commits == 1


# ------------------------------------------------------------- Hatchet 原生异步任务


class _FailingService:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc

    async def index_existing_document(
        self,
        _db: Any,
        _document_id: str,
        *,
        reparse: bool = False,
        doc_version=None,
        allow_success: bool = False,
    ) -> int:
        raise self.exc


def _patch_task_runtime(
    monkeypatch: pytest.MonkeyPatch, *, service: Any, session: _FakeSession
) -> list[dict[str, Any]]:
    """任务体替身装配；返回 ``release_index_claim_async`` 的调用记录。"""

    monkeypatch.setattr(tasks, "async_session_factory", lambda: lambda: session)
    monkeypatch.setattr(tasks, "IndexingService", lambda: service)
    releases: list[dict[str, Any]] = []

    async def _release(_db: Any, document_id: str, *, tenant_id: str) -> None:
        session.calls.append("release-claim")
        releases.append({"document_id": document_id, "tenant_id": tenant_id})

    monkeypatch.setattr(tasks.document_repository, "release_index_claim_async", _release)
    return releases


@pytest.mark.asyncio
async def test_task_retries_whitelisted_error_while_retries_remain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """可重试错误且还有次数 → 释放租约并提交，再原样抛出交由 Hatchet 退避重试，不写失败状态。"""

    session = _FakeSession()
    failure = AppError(ErrorCode.EMBEDDING_FAILED, "embedding upstream timeout")
    releases = _patch_task_runtime(monkeypatch, service=_FailingService(failure), session=session)
    marked: list[tuple[Any, ...]] = []

    async def _mark_failed(*args: Any, **_kwargs: Any) -> None:
        marked.append(args)

    monkeypatch.setattr(tasks, "_mark_failed", _mark_failed)

    with capture_logs() as logs:
        with pytest.raises(AppError) as exc_info:
            await index_document_task.aio_mock_run(
                IndexDocumentInput(
                    document_id=DOC_ID,
                    tenant_id=TENANT_ID,
                    kb_id=KB_ID,
                    request_id="req-1",
                    reparse=True,
                ),
                retry_count=0,
            )

    assert exc_info.value is failure, "必须原样抛出可重试异常，而不是包装为 NonRetryableError"
    assert not isinstance(exc_info.value, NonRetryableError)
    assert session.calls == [
        "rollback",
        "release-claim",
        "commit",
    ], "必须先释放租约并提交再交由 Hatchet 重试；否则重试的 CAS 永远抢不到"
    assert releases == [{"document_id": DOC_ID, "tenant_id": TENANT_ID}]
    assert marked == [], "可重试时不应写 status=2"
    assert [entry for entry in logs if entry.get("event") == FAILED_MESSAGE] == []
    assert session.closed, "即使触发重试，也必须关掉 Worker 自己的会话"
    assert "request_id" not in get_contextvars(), "重试路径同样要清掉关联标识"


@pytest.mark.asyncio
async def test_task_marks_failed_and_raises_non_retryable_for_permanent_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不可重试错误：不重试，写 status=2 + 脱敏固定文案 + 清租约 + 推 SSE，抛 NonRetryableError。

    **状态本身不在这条缝断言**：离线替身不模拟写语句对行的效果（它只证明「那条 UPDATE
    发出去了、写的是失败 + 固定文案」），库里那三列的值由真库用例
    ``test_marking_failed_really_writes_the_row_and_clears_the_lease`` 断言。
    """

    broker = console_events.InMemoryConsoleEventBroker()
    console_events.set_event_broker(broker)

    session = _FakeSession()
    document = _document()
    document.index_claimed_at = now()
    failure = AppError(ErrorCode.DOCUMENT_PARSE_FAILED, PARSE_FAILURE_TEXT)
    _patch_task_runtime(monkeypatch, service=_FailingService(failure), session=session)

    async def _get_by_id(_db: Any, _id: str) -> Any:
        return document

    monkeypatch.setattr(document_repository, "get_by_id", _get_by_id)

    with capture_logs() as logs:
        with pytest.raises(NonRetryableError):
            await index_document_task.aio_mock_run(
                IndexDocumentInput(
                    document_id=DOC_ID,
                    tenant_id=TENANT_ID,
                    kb_id=KB_ID,
                    request_id=None,
                    reparse=False,
                ),
                retry_count=0,
            )

    assert session.rollbacks == 1, "先回滚半成品事务"
    assert session.calls == [
        "rollback",
        "update:documents.status",
        "release-claim",
        "commit",
    ], "回滚半成品 → 写失败 → 清租约 → 一次提交"
    failed_write = session.statements[0]
    assert "status=2" in failed_write, "写的是失败状态"
    assert f"error_message='{INDEXING_FAILED_MESSAGE}'" in failed_write, "只写脱敏固定文案"
    assert PARSE_FAILURE_TEXT not in failed_write, "异常原文不得落库"
    assert session.commits == 1
    assert session.closed

    assert len(broker.published) == 1
    event_tenant, raw_event = broker.published[0]
    assert event_tenant == TENANT_ID
    assert json.loads(raw_event)["type"] == console_events.EVENT_DOCUMENT_FAILED

    failed = [entry for entry in logs if entry.get("event") == FAILED_MESSAGE]
    assert len(failed) == 1
    assert failed[0]["document_id"] == DOC_ID
    assert failed[0]["tenant_id"] == TENANT_ID
    assert failed[0]["kb_id"] == KB_ID


@pytest.mark.asyncio
async def test_task_marks_failed_when_retries_are_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """可重试错误但次数已用尽（retry_count=2）：不再重试，写失败终态并抛 NonRetryableError。"""

    broker = console_events.InMemoryConsoleEventBroker()
    console_events.set_event_broker(broker)

    session = _FakeSession()
    document = _document()
    failure = AppError(ErrorCode.EMBEDDING_FAILED, PARSE_FAILURE_TEXT)
    _patch_task_runtime(monkeypatch, service=_FailingService(failure), session=session)

    async def _get_by_id(_db: Any, _id: str) -> Any:
        return document

    monkeypatch.setattr(document_repository, "get_by_id", _get_by_id)

    with capture_logs() as logs:
        with pytest.raises(NonRetryableError):
            await index_document_task.aio_mock_run(
                IndexDocumentInput(
                    document_id=DOC_ID,
                    tenant_id=TENANT_ID,
                    kb_id=KB_ID,
                    request_id=None,
                    reparse=False,
                ),
                retry_count=2,
            )

    assert "status=2" in session.statements[0], "库里写的是失败（值本身在真库用例上验）"
    assert f"error_message='{INDEXING_FAILED_MESSAGE}'" in session.statements[0]
    assert len([entry for entry in logs if entry.get("event") == FAILED_MESSAGE]) == 1
    assert len(broker.published) == 1
    assert json.loads(broker.published[0][1])["type"] == console_events.EVENT_DOCUMENT_FAILED
    assert session.closed


@pytest.mark.asyncio
async def test_task_preserves_quota_chinese_message_for_20036_and_stops_retrying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """容量超限（20036）不可重试：保留后端中文容量提示落库、推送 SSE，并立即抛 NonRetryableError。"""

    broker = console_events.InMemoryConsoleEventBroker()
    console_events.set_event_broker(broker)

    quota_msg = "这一篇占 12.0 万 token，库上限 3 万 token（free 档），删掉旧文档或提额"
    session = _FakeSession()
    document = _document()
    failure = AppError(ErrorCode.KB_TOKEN_QUOTA_EXCEEDED, quota_msg)
    _patch_task_runtime(monkeypatch, service=_FailingService(failure), session=session)

    async def _get_by_id(_db: Any, _id: str) -> Any:
        return document

    monkeypatch.setattr(document_repository, "get_by_id", _get_by_id)

    with pytest.raises(NonRetryableError):
        await index_document_task.aio_mock_run(
            IndexDocumentInput(
                document_id=DOC_ID,
                tenant_id=TENANT_ID,
                kb_id=KB_ID,
            ),
            retry_count=0,
        )

    assert "status=2" in session.statements[0]
    assert quota_msg in session.statements[0], "20036 必须保留中文容量提示"
    assert INDEXING_FAILED_MESSAGE not in session.statements[0]
    assert len(broker.published) == 1
    assert json.loads(broker.published[0][1])["type"] == console_events.EVENT_DOCUMENT_FAILED
    assert session.closed


@pytest.mark.asyncio
async def test_task_passes_the_draft_number_from_the_payload_to_the_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """载荷里的稿号原样交给流水线（#173）：任务体**不读指针**。

    指针是活数据：回滚刚把它切回第 1 稿时，一个还在路上、本来算的是第 2 稿的任务若
    自己去读指针，就会把第 2 稿的内容写成第 1 稿的切片。所以稿号在投递那一刻固定，
    任务体只做搬运。
    """

    session = _FakeSession()
    observed: list[int | None] = []

    class _RecordingService:
        async def index_existing_document(
            self,
            _db: Any,
            _document_id: str,
            *,
            reparse: bool = False,
            doc_version: int | None = None,
            allow_success: bool = False,
        ) -> int:
            observed.append(doc_version)
            return 1

    _patch_task_runtime(monkeypatch, service=_RecordingService(), session=session)

    result = await index_document_task.aio_mock_run(
        IndexDocumentInput(
            document_id=DOC_ID,
            tenant_id=TENANT_ID,
            kb_id=KB_ID,
            doc_version=3,
        )
    )

    assert observed == [3], "载荷带的稿号必须原样进流水线"
    assert result == {"document_id": DOC_ID, "chunk_count": 1}
    assert session.closed


@pytest.mark.asyncio
async def test_task_passes_no_draft_when_the_payload_carries_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """载荷没带稿号时传 ``None``：流水线据此回落文档行的当前指针（老投递点）。"""

    session = _FakeSession()
    observed: list[int | None] = []

    class _RecordingService:
        async def index_existing_document(
            self,
            _db: Any,
            _document_id: str,
            *,
            reparse: bool = False,
            doc_version: int | None = None,
            allow_success: bool = False,
        ) -> int:
            observed.append(doc_version)
            return 1

    _patch_task_runtime(monkeypatch, service=_RecordingService(), session=session)

    await index_document_task.aio_mock_run(
        IndexDocumentInput(
            document_id=DOC_ID,
            tenant_id=TENANT_ID,
            kb_id=KB_ID,
        )
    )

    assert observed == [None]
    assert session.closed


@pytest.mark.asyncio
async def test_task_binds_request_id_for_the_duration_of_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """request_id 在任务运行期间可见（串起上传日志与 Worker 日志），结束后清空。"""

    session = _FakeSession()
    observed: list[dict[str, Any]] = []

    class _RecordingService:
        async def index_existing_document(
            self,
            _db: Any,
            _document_id: str,
            *,
            reparse: bool = False,
            doc_version=None,
            allow_success: bool = False,
        ) -> int:
            observed.append(get_contextvars())
            return 2

    _patch_task_runtime(monkeypatch, service=_RecordingService(), session=session)
    clear_contextvars()

    await index_document_task.aio_mock_run(
        IndexDocumentInput(
            document_id=DOC_ID,
            tenant_id=TENANT_ID,
            kb_id=KB_ID,
            request_id="req-1",
            reparse=False,
        )
    )

    assert observed == [{"request_id": "req-1"}]
    assert "request_id" not in get_contextvars()
    assert session.closed


# ------------------------------------------------------------ _is_retryable 真值表


@pytest.mark.parametrize(
    "code",
    [
        ErrorCode.API_TIMEOUT,
        ErrorCode.API_REQUEST_ERROR,
        ErrorCode.EMBEDDING_FAILED,
        ErrorCode.SYSTEM_BUSY,
    ],
)
def test_is_retryable_accepts_whitelisted_codes(code: ErrorCode) -> None:
    assert _is_retryable(AppError(code, "transient failure"))


@pytest.mark.parametrize(
    "exc",
    [
        AppError(ErrorCode.DOCUMENT_PARSE_FAILED, "bad document"),
        AppError(ErrorCode.DOCUMENT_CONTENT_EMPTY, "empty document"),
        AppError(ErrorCode.NOT_FOUND, "missing document"),
        AppError(ErrorCode.KB_TOKEN_QUOTA_EXCEEDED, "quota exceeded"),
        ValueError("embedding count mismatch"),
        RuntimeError("unexpected"),
    ],
)
def test_is_retryable_rejects_everything_else(exc: BaseException) -> None:
    assert not _is_retryable(exc)


# ---------------------------------------------------- Hatchet 并发策略与注册契约


def test_index_document_task_declares_tenant_round_robin_concurrency_and_retry_policy() -> None:
    """文档索引任务必须声明按 ``input.tenant_id`` 的 ``GROUP_ROUND_ROBIN`` 并发限流与重试退避。"""

    assert index_document_task.name == "index-document"
    assert index_document_task.input_validator_type is IndexDocumentInput
    assert index_document_task._config.default_priority == "HIGH"

    strategies = index_document_task._task._concurrency or []
    assert len(strategies) == 1, f"expected single tenant ConcurrencyStrategy, got {strategies}"
    strategy = strategies[0]
    assert strategy.expression == "input.tenant_id"
    assert strategy.strategy == "GROUP_ROUND_ROBIN"
    assert strategy.max_runs == settings.TENANT_MAX_CONCURRENT_INDEX

    assert index_document_task._task._retries == 2
    assert index_document_task._task._backoff_factor == 2.0
    assert index_document_task._task._backoff_max == timedelta(seconds=60)


def test_hatchet_collect_workflows_registers_index_document_task() -> None:
    """Hatchet 单 Worker 注册清单可离线发现 ``app.tasks.indexing.index_document_task``。"""

    assert ("app.tasks.indexing", "index_document_task") in hatchet_app.TASK_SPECS
    workflows = hatchet_app.collect_workflows(
        task_specs=[("app.tasks.indexing", "index_document_task")]
    )
    assert workflows == [index_document_task]


# ------------------------------------------------- 首个版本行（#175：每篇成功文档恰好一条）
#
# 不变量：**每篇索引成功的文档恰好一条当前稿版本行，且与指针一致**。
# 上传链路（`document_service.upload`）不建版本行——它只登记文档；版本行由索引成功那一笔
# 补上，于是「T3 之后新上传的文档没有版本行」这个洞在这里合上。


def _added_versions(env: SimpleNamespace) -> list[Any]:
    from app.models.document_version import DocumentVersion

    return [row for row in env.session.added if isinstance(row, DocumentVersion)]


def test_service_records_the_first_version_row_for_the_current_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有版本行 → 按**这次索引的正文**补一条，且与切片、状态落在同一笔事务里。"""

    from app.models.document_version import DocumentVersion
    from app.utils.checksum import checksum_of

    calls: list[str] = []
    pieces = [SplitPiece(text="first piece", metadata={"heading_path": "Intro"})]
    env = _patch_service_environment(
        monkeypatch, calls, pieces=pieces, vectors=[[0.1]], parsed_content=PARSED_TEXT
    )

    asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    rows = _added_versions(env)
    assert len(rows) == 1
    row = rows[0]
    assert isinstance(row, DocumentVersion)
    assert (row.document_id, row.version, row.status) == (DOC_ID, 1, "current")
    assert row.content == PARSED_TEXT, "版本行里的正文就是这次索引用的那一份"
    assert row.checksum == checksum_of(PARSED_TEXT), "校验和走同一个入口"
    assert env.session.commits == 2, "补版本行不额外提交：它是 Tx2 的一部分"
    assert calls.index("add:main") < calls.index("update:documents.status")


def test_service_does_not_add_a_second_version_row_when_one_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已经有这一稿的版本行 → 一条都不加（重复投递不许把版本表写重）。"""

    from app.models.document_version import DocumentVersion
    from app.repositories import document_version_repository
    from app.utils.checksum import checksum_of

    existing = DocumentVersion(
        id="v1",
        document_id=DOC_ID,
        version=1,
        content=PARSED_TEXT,
        checksum=checksum_of(PARSED_TEXT),
        status="current",
    )

    async def _existing(_db: Any, _document_id: str, _version: int) -> Any:
        return existing

    calls: list[str] = []
    env = _patch_service_environment(
        monkeypatch, calls, pieces=[SplitPiece(text="p", metadata={})], vectors=[[0.1]]
    )
    monkeypatch.setattr(document_version_repository, "get_by_version", _existing)

    asyncio.run(env.service.index_existing_document(env.session, DOC_ID))

    assert _added_versions(env) == []


def test_service_never_fabricates_a_version_row_for_an_older_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """迟到的**重解析**任务带着旧稿号时，不许为那一稿凭空建行。

    重解析走的是「按源文件再解析一遍」那条分支（压根不查版本表），所以它真的会带着一个
    不等于当前指针的稿号跑完。给它建行等于在时间轴上编造一稿：正文是**现在**的源文件，
    稿号却是旧的。
    """

    document = _document()
    document.current_version = 2
    calls: list[str] = []
    env = _patch_service_environment(
        monkeypatch,
        calls,
        pieces=[SplitPiece(text="p", metadata={})],
        vectors=[[0.1]],
        document=document,
        parsed_content=PARSED_TEXT,
    )

    asyncio.run(
        env.service.index_existing_document(env.session, DOC_ID, doc_version=1, reparse=True)
    )

    assert _added_versions(env) == []


# ------------------------------------ 重解析写回同一稿（#182：正文真值只有一个地方）
#
# 不变量：**重解析之后，这一稿的版本行正文就是本次解析结果，文档行正文也是它**。
# 在那之前 ``reparse=True`` 只改写文档行，版本行留着上一份解析产物——「正文真值在版本表」
# 当场分叉，而 T10 的对账第一条硬检查正好是「文档正文 == 当前稿正文」。


def test_reparse_writes_the_parsed_text_back_to_the_same_draft_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """重解析的产物落在**同一稿的版本行**上：正文与校验和换掉，稿号不变、不新增行。

    文档行跟着同步（那一稿就是当前稿），于是「文档正文 == 当前稿正文」当场成立。
    校验和必须跟着换：对账读的是它，只换正文会让两列互相矛盾。
    """

    from app.models.document_version import DocumentVersion
    from app.repositories import document_version_repository
    from app.utils.checksum import checksum_of

    version_row = DocumentVersion(
        id="v1",
        document_id=DOC_ID,
        version=1,
        content="旧解析结果（2025 版）",
        checksum=checksum_of("旧解析结果（2025 版）"),
        status="current",
        source_file_path="tenant_demo/doc-1.v1.md",
    )

    async def _existing_version(_db: Any, _document_id: str, _version: int) -> Any:
        return version_row

    monkeypatch.setattr(document_version_repository, "get_by_version", _existing_version)
    # 这条用例验的是**写回哪一行**，解析本身换成替身：「解析器读到了什么字节」由
    # ``test_reparse_reads_the_source_file_of_the_target_draft`` 用真文件钉。
    monkeypatch.setattr(
        indexing_service,
        "parse_source_file",
        lambda _path, *, filename=None: ParsedDocument(
            content=REPARSED_TEXT, source_type="markdown"
        ),
    )

    document = _document()
    document.content = "旧解析结果（2025 版）"
    calls: list[str] = []
    env = _patch_service_environment(
        monkeypatch,
        calls,
        pieces=[SplitPiece(text="p", metadata={})],
        vectors=[[0.1]],
        document=document,
        parsed_content=REPARSED_TEXT,
    )

    asyncio.run(env.service.index_existing_document(env.session, DOC_ID, reparse=True))

    assert version_row.content == REPARSED_TEXT, "版本行正文必须是本次解析结果"
    assert version_row.checksum == checksum_of(REPARSED_TEXT), "校验和跟着正文一起换"
    assert (version_row.version, version_row.status) == (1, "current"), "稿号与状态不变"
    assert _added_versions(env) == [], "重解析不新增版本行"
    assert env.document.content == REPARSED_TEXT, "文档行跟着当前稿同步"
    assert env.session.commits == 2, "写回不额外提交：它是 Tx2 的一部分"


def test_reparse_reads_the_source_file_of_the_target_draft(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """重解析读的是**这一稿自己的**源文件，不是文档行上那份（它可能已经是别的稿的字节）。

    每一稿的源文件路径都带稿号（``<doc>.v<N><ext>``），而文档行上的那份只指向"最新一次
    上传"。读文档行时，重解析第 1 稿会解析到第 2 稿的字节——症状是「重建之后内容莫名其妙
    变了」，既不报错也不留痕。

    这也是一篇迟到任务：指针已经前移到第 2 稿，所以第 1 稿的产物只落在它自己那行版本记录
    上，不覆盖文档行。
    """

    from app.models.document_version import DocumentVersion
    from app.repositories import document_version_repository
    from app.utils.checksum import checksum_of

    draft_file = tmp_path / "doc.v1.md"
    draft_file.write_text("# 第一稿\n\n第一稿的正文", encoding="utf-8", newline="\n")
    later_draft_file = tmp_path / "doc.v2.md"
    later_draft_file.write_text("# 第二稿\n\n第二稿的正文", encoding="utf-8", newline="\n")

    version_row = DocumentVersion(
        id="v1",
        document_id=DOC_ID,
        version=1,
        content="第一稿的旧解析结果",
        checksum=checksum_of("第一稿的旧解析结果"),
        status="archived",
        source_file_path=str(draft_file),
    )

    async def _existing_version(_db: Any, _document_id: str, _version: int) -> Any:
        return version_row

    monkeypatch.setattr(document_version_repository, "get_by_version", _existing_version)

    document = _document()
    document.current_version = 2
    document.content = "第一稿的旧正文"
    document.source_file_path = str(later_draft_file)
    document.source_filename = "doc.md"
    env = _patch_service_environment(
        monkeypatch,
        [],
        pieces=[SplitPiece(text="p", metadata={})],
        vectors=[[0.1]],
        document=document,
        patch_parse=False,
    )

    asyncio.run(
        env.service.index_existing_document(env.session, DOC_ID, doc_version=1, reparse=True)
    )

    assert version_row.content == "# 第一稿\n\n第一稿的正文", "读的是这一稿自己的源文件"
    assert "第二稿" not in version_row.content, "读到了另一稿的字节"
    assert env.document.content == "第一稿的旧正文", "旧稿的产物不覆盖文档行"


def test_reparse_fails_on_a_draft_without_a_source_file_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """目标稿没有可读源文件 → 沿用既有错误码 20023，且一条写都没发生（不留半份）。

    JSON 提交的稿次没有源文件。这时拿文档行那份顶替是**更坏**的选择：那份字节属于
    最新一次上传，不是这一稿的——解析出来会是一份「标着第 N 稿、装着别的稿正文」的
    正文，而它恰好是 T10 对账要抓的分歧。宁可报错：正文、校验和、切片、状态全保持原样。
    """

    from app.models.document_version import DocumentVersion
    from app.repositories import document_version_repository
    from app.utils.checksum import checksum_of

    decoy_file = tmp_path / "doc.v2.md"
    decoy_file.write_text("# 第二稿\n\n第二稿的正文", encoding="utf-8", newline="\n")

    version_row = DocumentVersion(
        id="v1",
        document_id=DOC_ID,
        version=1,
        content="第一稿的正文",
        checksum=checksum_of("第一稿的正文"),
        status="current",
        source_file_path=None,
    )

    async def _existing_version(_db: Any, _document_id: str, _version: int) -> Any:
        return version_row

    monkeypatch.setattr(document_version_repository, "get_by_version", _existing_version)

    document = _document()
    document.content = "第一稿的正文"
    document.source_file_path = str(decoy_file)
    document.source_filename = "doc.v2.md"
    env = _patch_service_environment(
        monkeypatch,
        [],
        pieces=[SplitPiece(text="p", metadata={})],
        vectors=[[0.1]],
        document=document,
        patch_parse=False,
    )

    with pytest.raises(AppError) as exc_info:
        asyncio.run(env.service.index_existing_document(env.session, DOC_ID, reparse=True))

    assert exc_info.value.code is ErrorCode.DOCUMENT_PARSE_FAILED
    assert (version_row.content, version_row.checksum) == (
        "第一稿的正文",
        checksum_of("第一稿的正文"),
    ), "版本行原样不动"
    assert env.document.content == "第一稿的正文", "文档行原样不动"
    assert env.session.commits == 1, "只有抢占那一笔提交；Tx2 一次都没提交"
    assert (env.stores[0].deleted, env.stores[0].written) == ([], []), "没有半份写入"
    assert _added_versions(env) == [], "不补行、不新增版本行"
