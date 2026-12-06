"""语义旁证（#109）的离线测试：算分口径、报告措辞、失败留痕、控制台两端点。

**只测外部可观察行为**：聚合出来的数字、落盘的三个文件、HTTP 响应体。
裁判与召回都从参数注入，所以这里既不连模型也不连检索——真实裁判由
``scripts/eval_side_evidence.py`` 自己装配（那一层靠一次实跑验证，不靠单测）。
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Sequence

import pytest

from app.services.side_evidence import (
    CaseResult,
    aggregate,
    build_report,
    diagnose_all_unscored,
    run_side_evidence,
)

CASES = [
    {"id": "q1", "type": "colloquial", "question": "退款多久到账", "answer": "7 天"},
    {"id": "q2", "type": "table_lookup", "question": "标准款吞吐多少", "answer": "900 Mbps"},
    {"id": "q3", "type": "absent", "question": "支持刷脸支付吗", "answer": "片段未提及"},
]


class _Judge:
    """可编程的假裁判：按题号决定回什么，``raise_for`` 里的题会抛错。"""

    def __init__(
        self,
        *,
        cp: dict[str, float | None],
        cr: dict[str, float | None],
        raise_for: tuple[str, ...] = (),
    ) -> None:
        self._cp = cp
        self._cr = cr
        self._raise_for = raise_for
        self.seen: list[str] = []

    @property
    def model(self) -> str:
        return "fake-judge-v1"

    def _pick(self, table: dict[str, float | None], question: str, which: str) -> float | None:
        for qid, case in ((case["id"], case) for case in CASES):
            if case["question"] == question:
                if qid in self._raise_for:
                    raise RuntimeError(f"{which} judge unavailable")
                return table.get(qid)
        raise AssertionError(f"未预置的问题：{question}")

    async def context_precision(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None:
        return self._pick(self._cp, question, "precision")

    async def context_recall(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None:
        return self._pick(self._cr, question, "recall")


def _retrieve_of(*contexts: str):
    """固定召回结果的异步替身（跑批是异步的，`retrieve` 也必须是 awaitable）。"""

    async def _retrieve(question: str) -> list[str]:
        return list(contexts)

    return _retrieve


def test_unscored_cases_are_excluded_from_the_mean_not_counted_as_zero() -> None:
    """裁判没评上的题**不进分母**——把它当 0 算，一次账单问题会被读成一次检索退化。"""

    results = [
        CaseResult(id="a", type="t", question="q", cp=1.0, cr=1.0),
        CaseResult(id="b", type="t", question="q", cp=None, cr=None, error="timeout"),
    ]

    summary = aggregate(results)

    assert summary["context_precision"] == 1.0  # 不是 0.5
    assert summary["count"] == 2 and summary["scored"] == 1 and summary["unscored"] == 1
    assert summary["errors"] == ["b"]


def test_by_type_is_reported_even_when_one_type_is_empty() -> None:
    results = [
        CaseResult(id="a", type="colloquial", question="q", cp=0.5, cr=0.5),
        CaseResult(id="b", type="table_lookup", question="q", cp=None, cr=None, error="boom"),
    ]

    summary = aggregate(results)

    assert summary["by_type"]["colloquial"]["context_precision"] == 0.5
    assert summary["by_type"]["table_lookup"]["context_precision"] is None
    assert summary["by_type"]["table_lookup"]["unscored"] == 1


def test_report_says_it_is_side_evidence_and_names_the_ruler() -> None:
    """报告第一屏必须能回答：这是旁证（不阻断）、用哪把尺子、换尺子不可比。"""

    text = build_report(
        run_id="20260101T000000Z",
        judge_model="fake-judge-v1",
        summary=aggregate([CaseResult(id="a", type="t", question="q", cp=0.8, cr=0.9)]),
        results=[CaseResult(id="a", type="t", question="q", cp=0.8, cr=0.9)],
    )

    assert "旁证" in text and "不阻断" in text
    assert "fake-judge-v1" in text
    assert "不可直接比较" in text or "不可比" in text
    assert "context_precision" in text and "context_recall" in text


def test_per_case_failure_is_recorded_and_does_not_abort_the_run(tmp_path: Path) -> None:
    judge = _Judge(
        cp={"q1": 1.0, "q2": 0.0, "q3": 1.0},
        cr={"q1": 1.0, "q2": 0.0, "q3": 1.0},
        raise_for=("q2",),
    )

    result = asyncio.run(
        run_side_evidence(
            cases=CASES,
            judge=judge,
            retrieve=_retrieve_of("片段一", "片段二"),
            out_dir=tmp_path,
            run_id="r1",
        )
    )

    # 一题失败不该让整轮「全绿」：是 partial，有效分照留、缺的那题单列。
    assert result["status"] == "partial"
    assert result["summary"]["scored"] == 2
    assert result["summary"]["errors"] == ["q2"]
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "已从平均里排除" in report and "q2" in report


def test_a_partially_scored_run_is_neither_ok_nor_failed(tmp_path: Path) -> None:
    """配额打到一半（前几题评上、后面全 429）不能说成「全绿」，也不能抹掉有效分。"""

    judge = _Judge(
        cp={"q1": 1.0, "q2": 1.0, "q3": 1.0},
        cr={"q1": 1.0, "q2": 1.0, "q3": 1.0},
        raise_for=("q2", "q3"),
    )

    result = asyncio.run(
        run_side_evidence(
            cases=CASES,
            judge=judge,
            retrieve=_retrieve_of("片段"),
            out_dir=tmp_path,
            run_id="r5",
        )
    )

    assert result["status"] == "partial"
    assert result["summary"]["scored"] == 1 and result["summary"]["unscored"] == 2
    assert "没评上" in (result["error"] or "")
    assert json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))["status"] == "partial"


def test_nothing_scored_marks_the_run_failed_with_a_reason(tmp_path: Path) -> None:
    """一道都没评上不是「分数低」，是「裁判这条路没通」。"""

    judge = _Judge(
        cp={"q1": 1.0, "q2": 1.0, "q3": 1.0},
        cr={"q1": 1.0, "q2": 1.0, "q3": 1.0},
        raise_for=("q1", "q2", "q3"),
    )

    result = asyncio.run(
        run_side_evidence(
            cases=CASES,
            judge=judge,
            retrieve=_retrieve_of("片段"),
            out_dir=tmp_path,
            run_id="r2",
        )
    )

    assert result["status"] == "failed"
    assert result["error"] and "没评上" in result["error"]
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["status"] == "failed" and status["error"]


def test_run_writes_three_files_and_never_stores_source_text_outside_them(tmp_path: Path) -> None:
    judge = _Judge(cp={"q1": 1.0, "q2": 0.5, "q3": 1.0}, cr={"q1": 1.0, "q2": 0.5, "q3": 1.0})

    asyncio.run(
        run_side_evidence(
            cases=CASES,
            judge=judge,
            retrieve=_retrieve_of("机密片段"),
            out_dir=tmp_path,
            run_id="r3",
        )
    )

    assert {"report.md", "results.json", "status.json"} <= {
        path.name for path in tmp_path.iterdir()
    }
    payload = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert payload["judge_model"] == "fake-judge-v1"
    assert payload["summary"]["scored"] == 3
    # 产物里只留题面与分数，没有召回片段的正文：正文是运行时的东西，不进档案。
    assert "机密片段" not in (tmp_path / "results.json").read_text(encoding="utf-8")


def test_limit_runs_only_the_first_n_cases(tmp_path: Path) -> None:
    judge = _Judge(cp={case["id"]: 1.0 for case in CASES}, cr={case["id"]: 1.0 for case in CASES})

    result = asyncio.run(
        run_side_evidence(
            cases=CASES,
            judge=judge,
            retrieve=_retrieve_of("片段"),
            out_dir=tmp_path,
            run_id="r4",
            limit=2,
        )
    )

    assert result["summary"]["count"] == 2


# ──────────────────────────────────────────────── 控制台两端点（直接调函数，绕开认证脚手架）


def _identity() -> Any:
    """控制面身份的最小形状：端点只读它的 tenant_id。"""

    from types import SimpleNamespace

    return SimpleNamespace(tenant_id="tenant_demo")


@pytest.mark.asyncio
async def test_trigger_returns_a_run_id_and_queues_exactly_once(
    monkeypatch: pytest.MonkeyPatch, _offline_dispatch: Any
) -> None:
    from app.api.routes import console_eval

    persisted: list[dict[str, Any]] = []

    async def _fake_upsert(_db: Any, run_id: str, **fields: Any) -> Any:
        persisted.append({"run_id": run_id, **fields})
        return None

    async def _fake_commit(_db: Any) -> None:
        return None

    monkeypatch.setattr(console_eval, "upsert_ragas_run", _fake_upsert)
    monkeypatch.setattr(console_eval, "async_commit_now", _fake_commit)

    body = await console_eval.trigger_side_evidence(
        identity=_identity(),
        db=None,  # type: ignore[arg-type]
        tx=None,  # type: ignore[arg-type]
    )

    assert body.data["status"] == "queued"
    assert len(persisted) == 1
    assert persisted[0]["run_id"] == body.data["run_id"]
    assert len(_offline_dispatch.side_evidence.calls) == 1
    payload = _offline_dispatch.side_evidence.calls[0]["payload"]
    assert payload["out_dir"] is None
    assert re.match(r"^\d{8}T\d{6}Z$", body.data["run_id"])


@pytest.mark.asyncio
async def test_status_of_unknown_run_is_queued_not_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """任务还在队列里时既不是「没有这次跑」也不是「跑完了」。"""

    from app.api.routes import console_eval

    async def _none_run(_db: Any, _run_id: str) -> None:
        return None

    monkeypatch.setattr(console_eval, "get_ragas_run", _none_run)

    body = await console_eval.side_evidence_status(
        run_id="20260101T000000Z",
        include_cases=False,
        identity=_identity(),
        db=None,  # type: ignore[arg-type]
    )

    assert body.data["status"] == "queued"
    assert body.data["summary"] is None


@pytest.mark.asyncio
async def test_status_reads_the_facts_the_worker_wrote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.routes import console_eval
    from app.models.ragas_eval import RagasEvalRun

    row = RagasEvalRun(
        run_id="20260101T000000Z",
        status="ok",
        error=None,
        judge_model="fake-judge-v1",
        summary={"context_precision": 0.7, "scored": 50},
        report_markdown="# 报告",
        endpoints=["rewrite"],
        endpoints_summary=[],
    )

    async def _fake_get(_db: Any, rid: str) -> RagasEvalRun | None:
        return row if rid == "20260101T000000Z" else None

    monkeypatch.setattr(console_eval, "get_ragas_run", _fake_get)

    body = await console_eval.side_evidence_status(
        run_id="20260101T000000Z",
        include_cases=False,
        identity=_identity(),
        db=None,  # type: ignore[arg-type]
    )

    assert body.data["status"] == "ok"
    assert body.data["judge_model"] == "fake-judge-v1"
    assert body.data["summary"]["context_precision"] == 0.7
    assert body.data["has_report"] is True
    assert body.data["report_path"].endswith("report.md")


@pytest.mark.asyncio
async def test_a_traversal_shaped_run_id_is_treated_as_absent() -> None:
    """run_id 只放行本服务自己生成的形状。"""

    from app.api.routes import console_eval

    body = await console_eval.side_evidence_status(
        run_id="../../etc",
        include_cases=False,
        identity=_identity(),
        db=None,  # type: ignore[arg-type]
    )

    assert body.data["status"] == "queued"


@pytest.mark.asyncio
async def test_admin_can_read_a_run_from_any_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """语义评测是平台自检产物，对所有管理员可读。"""

    from app.api.routes import console_eval
    from app.models.ragas_eval import RagasEvalRun

    row = RagasEvalRun(
        run_id="20260101T000000Z",
        status="ok",
        error=None,
        judge_model="fake-judge-v1",
        tenant_id="tenant_somebody_else",
        endpoints=["rewrite"],
        endpoints_summary=[],
    )

    async def _fake_get(_db: Any, _rid: str) -> RagasEvalRun:
        return row

    monkeypatch.setattr(console_eval, "get_ragas_run", _fake_get)

    body = await console_eval.side_evidence_status(
        run_id="20260101T000000Z",
        include_cases=False,
        identity=_identity(),
        db=None,  # type: ignore[arg-type]
    )

    assert body.data["status"] == "ok"
    assert body.data["judge_model"] == "fake-judge-v1"


@pytest.mark.asyncio
async def test_a_run_without_a_tenant_record_is_still_readable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """早期回填跑批没有 `tenant_id`：照常可读。"""

    from app.api.routes import console_eval
    from app.models.ragas_eval import RagasEvalRun

    row = RagasEvalRun(
        run_id="20260101T000000Z",
        status="ok",
        error=None,
        judge_model="fake-judge-v1",
        tenant_id=None,
        endpoints=["rewrite"],
        endpoints_summary=[],
    )

    async def _fake_get(_db: Any, _rid: str) -> RagasEvalRun:
        return row

    monkeypatch.setattr(console_eval, "get_ragas_run", _fake_get)

    body = await console_eval.side_evidence_status(
        run_id="20260101T000000Z",
        include_cases=False,
        identity=_identity(),
        db=None,  # type: ignore[arg-type]
    )

    assert body.data["status"] == "ok"


# ───────────────────────────────────────── 全是「没评上」时，原因要指对地方

_QUOTA_ERROR = (
    "InstructorRetryException: Error code: 429 - {'error': {'code': 'AccountQuotaExceeded', "
    "'message': 'You have exceeded the weekly usage quota. It will reset at "
    "2026-11-16 00:00:00 +0800 CST.'}}"
)


def test_all_unscored_because_of_quota_says_quota_not_credentials() -> None:
    """真实事故：50 题全 429，状态却写「检查裁判凭据 / 模型可用性」。

    人会去翻 Key、翻 base_url、翻模型配置——全都不对，真正要做的是等额度恢复。
    这条断言钉住「原因指向额度」，并且把恢复时间带出来。
    """

    message = diagnose_all_unscored([_QUOTA_ERROR])

    assert "配额" in message
    assert "2026-11-16 00:00:00 +0800" in message
    # 不能再把人送去查凭据。
    assert "凭据" not in message.split("这不是")[0]


def test_all_unscored_because_of_auth_points_at_credentials() -> None:
    message = diagnose_all_unscored(["AuthenticationError: Error code: 401 - invalid api key"])

    assert "鉴权失败" in message
    assert "API Key" in message


def test_quota_wins_when_both_quota_and_auth_appear_in_one_run() -> None:
    """一轮里同时凑齐两件事时先说额度：反过来的顺序会把一个只是没额度的账号拖去翻配置。"""

    message = diagnose_all_unscored([_QUOTA_ERROR, "AuthenticationError: 401 unauthorized"])

    assert "配额" in message


def test_unrecognised_failures_point_at_the_per_case_errors_file() -> None:
    """认不出原因时，至少告诉人去哪儿看逐题原因，而不是编一个。"""

    message = diagnose_all_unscored(["TimeoutError: x"])

    assert "results.json" in message


# ───────────────────────────────────────── 并发与进度（性能事故之后补的）


class _ConcurrencyProbe:
    """数「同一时刻有几题在飞」：并行与串行的区别用峰值表达，不靠计时猜。"""

    def __init__(self) -> None:
        self.active = 0
        self.peak = 0

    async def retrieve(self, question: str) -> list[str]:
        self.active += 1
        self.peak = max(self.peak, self.active)
        # 让出控制权，好让其它任务也拿到信号量——没有这一步就看不出并发。
        await asyncio.sleep(0.01)
        self.active -= 1
        return ["片段"]

    async def context_precision(self, *, question: str, contexts: Sequence[str], reference: str):
        return 1.0

    async def context_recall(self, *, question: str, contexts: Sequence[str], reference: str):
        return 1.0


def _probe_judge(probe: _ConcurrencyProbe):
    class _JudgeLike:
        @property
        def model(self) -> str:
            return "fake-judge-v1"

        async def context_precision(self, **kwargs):
            return await probe.context_precision(**kwargs)

        async def context_recall(self, **kwargs):
            return await probe.context_recall(**kwargs)

    return _JudgeLike()


def test_cases_run_concurrently_up_to_the_limit(tmp_path: Path) -> None:
    """`concurrency=4` 时应当**真的有 4 题同时在飞**。

    为什么用「同时在飞的最大值」而不是计时：计时会随机器负载抖动（CI 上必红），
    而峰值并发是确定性的。串行实现这里峰值会是 1——这正是修复前后要区分的东西。
    """

    probe = _ConcurrencyProbe()
    cases = [
        {"id": f"q{i}", "type": "colloquial", "question": f"问题{i}", "answer": "答案"}
        for i in range(8)
    ]

    asyncio.run(
        run_side_evidence(
            cases=cases,
            judge=_probe_judge(probe),
            retrieve=probe.retrieve,
            out_dir=tmp_path,
            run_id="r-concurrent",
            concurrency=4,
        )
    )

    assert probe.peak == 4, f"并发没生效，峰值为 {probe.peak}"


def test_concurrency_of_one_stays_serial(tmp_path: Path) -> None:
    """下限要守得住：`concurrency=1` 时峰值必须还是 1（配置写了 1 就不能偷偷并发）。"""

    probe = _ConcurrencyProbe()
    cases = [{"id": "q1", "type": "colloquial", "question": "问题", "answer": "答案"}]

    asyncio.run(
        run_side_evidence(
            cases=cases,
            judge=_probe_judge(probe),
            retrieve=probe.retrieve,
            out_dir=tmp_path,
            run_id="r-serial",
            concurrency=1,
        )
    )

    assert probe.peak == 1


def test_progress_is_visible_while_the_run_is_still_going(tmp_path: Path) -> None:
    """跑批**进行中**就要能读到 `done/total`。

    事故现场：界面只有一个没有尽头的「running」，人只能猜还要多久。这里在第一次裁判
    调用时去读 `status.json`——那一刻必须已经有 `running` + `progress`，且 `total` 已知。
    """

    seen: list[dict[str, Any]] = []

    class _SpyJudge:
        @property
        def model(self) -> str:
            return "fake-judge-v1"

        async def _snapshot(self) -> None:
            if not seen:
                seen.append(json.loads((tmp_path / "status.json").read_text(encoding="utf-8")))

        async def context_precision(self, **_: Any) -> float:
            await self._snapshot()
            return 1.0

        async def context_recall(self, **_: Any) -> float:
            return 1.0

    async def _retrieve(question: str) -> list[str]:
        return ["片段"]

    cases = [
        {"id": f"q{i}", "type": "colloquial", "question": f"问题{i}", "answer": "答案"}
        for i in range(3)
    ]

    asyncio.run(
        run_side_evidence(
            cases=cases,
            judge=_SpyJudge(),
            retrieve=_retrieve,
            out_dir=tmp_path,
            run_id="r-progress",
            concurrency=1,
        )
    )

    assert seen, "第一次裁判调用时没读到 status.json"
    assert seen[0]["status"] == "running"
    assert seen[0]["progress"] == {"done": 0, "total": 3}

    final = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert final["progress"] == {"done": 3, "total": 3}


@pytest.mark.asyncio
async def test_side_evidence_task_is_native_async_hatchet_task_and_never_closes_shared_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#296：旁证任务为 Hatchet 原生异步任务（无 Celery / 常驻线程循环桥接），且不自关共享客户端。"""

    from datetime import timedelta

    from app import hatchet_app
    from app.tasks import side_evidence as task_mod

    assert ("app.tasks.side_evidence", "run_side_evidence_task") in hatchet_app.TASK_SPECS
    assert hatchet_app.collect_workflows(
        [("app.tasks.side_evidence", "run_side_evidence_task")]
    ) == [task_mod.run_side_evidence_task]
    assert task_mod.run_side_evidence_task.name == "run-side-evidence"
    assert task_mod.run_side_evidence_task.input_validator_type is task_mod.SideEvidenceInput
    assert task_mod.run_side_evidence_task._task._retries == 0
    assert task_mod.run_side_evidence_task._task._execution_timeout >= timedelta(hours=1)

    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"cases": [{"status": "ok", "id": "q1"}]}), encoding="utf-8")

    observed: list[dict[str, Any]] = []
    persisted_states: list[dict[str, Any]] = []

    async def _fake_persist(run_id: str, **fields: Any) -> None:
        persisted_states.append({"run_id": run_id, **fields})

    async def _fake_run(**kwargs: Any) -> dict[str, Any]:
        observed.append(kwargs)
        return {"status": "ok", "summary": {"scored": 1}}

    monkeypatch.setattr(task_mod, "_persist_ragas_run_state", _fake_persist)
    monkeypatch.setattr(task_mod, "_run_side_evidence", _fake_run)

    result = await task_mod.run_side_evidence_task.aio_mock_run(
        task_mod.SideEvidenceInput(
            run_id="unit-run",
            out_dir=None,
            limit=5,
            answers_path=str(answers),
            tenant_id="tenant-demo",
        )
    )

    assert result == {"status": "ok", "run_id": "unit-run"}
    assert len(observed) == 1
    assert observed[0]["run_id"] == "unit-run"
    assert observed[0]["out_dir"] is None
    assert observed[0]["limit"] == 5
    assert observed[0]["tenant_id"] == "tenant-demo"
    # 启动前已写入 PG running 状态，且零磁盘落盘
    assert persisted_states[0]["status"] == "running"
    assert persisted_states[0]["tenant_id"] == "tenant-demo"

    source = Path(task_mod.__file__).read_text(encoding="utf-8")
    assert "celery_app" not in source
    assert "run_in_worker_loop" not in source
    assert "aclose_http_client" not in source
    assert "asyncio.run" not in source


@pytest.mark.asyncio
async def test_side_evidence_task_writes_failed_status_on_empty_cases_or_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """答案集为空或跑批抛异常时，Hatchet 任务必须向 PostgreSQL 写入 failed 状态与原因而非裸崩。"""

    from app.tasks import side_evidence as task_mod

    persisted_by_run: dict[str, list[dict[str, Any]]] = {}

    async def _fake_persist(run_id: str, **fields: Any) -> None:
        persisted_by_run.setdefault(run_id, []).append(fields)

    monkeypatch.setattr(task_mod, "_persist_ragas_run_state", _fake_persist)

    # 1) 空答案集
    empty_answers = tmp_path / "empty_answers.json"
    empty_answers.write_text(json.dumps({"cases": []}), encoding="utf-8")

    res_empty = await task_mod.run_side_evidence_task.aio_mock_run(
        task_mod.SideEvidenceInput(
            run_id="empty-run",
            out_dir=None,
            answers_path=str(empty_answers),
            tenant_id="tenant-demo",
        )
    )
    assert res_empty == {"status": "failed", "run_id": "empty-run"}
    empty_status = persisted_by_run["empty-run"][-1]
    assert empty_status["status"] == "failed"
    assert "没有可用的答案集" in empty_status["error"]

    # 2) 运行时异常兜底落终态
    ok_answers = tmp_path / "ok_answers.json"
    ok_answers.write_text(json.dumps({"cases": [{"status": "ok", "id": "q1"}]}), encoding="utf-8")

    async def _boom(**_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("judge gateway down")

    monkeypatch.setattr(task_mod, "_run_side_evidence", _boom)

    res_crash = await task_mod.run_side_evidence_task.aio_mock_run(
        task_mod.SideEvidenceInput(
            run_id="crash-run",
            out_dir=None,
            answers_path=str(ok_answers),
            tenant_id="tenant-demo",
        )
    )
    assert res_crash == {"status": "failed", "run_id": "crash-run"}
    crash_status = persisted_by_run["crash-run"][-1]
    assert crash_status["status"] == "failed"
    assert "RuntimeError: judge gateway down" in crash_status["error"]
