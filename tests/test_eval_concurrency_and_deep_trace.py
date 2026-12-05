"""评测并发、多跳轨迹落盘、RAGAS 裁判理由与 ResearchCitation 序列化回归测试。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from app.eval.dataset import EvalDataset, EvalQuestion
from app.eval.isolation import EvalIsolationBackend, eval_document_id
from app.eval.runner import run_stage
from app.eval.scoring import AnswerUnit
from app.schemas.research import ResearchCitation
from app.services.side_evidence import (
    CaseResult,
    RetrievalBundle,
    run_multi_endpoint_side_evidence,
    write_run,
)


class _DummyIsolationBackend(EvalIsolationBackend):
    async def get_kb(self, tenant_id: str, kb_id: str) -> dict[str, Any] | None:
        return {
            "id": kb_id,
            "tenant_id": tenant_id,
            "split_strategy": "structure",
            "settings": {"chunk_size": 512},
            "name": "eval",
            "description": "",
        }

    async def ensure_kb(self, **kwargs: Any) -> None:
        return None

    async def list_ready_doc_ids(self, tenant_id: str, kb_id: str) -> set[str]:
        return {eval_document_id("test-conc", "structure", "doc_a")}

    async def upsert_queued_document(self, **kwargs: Any) -> None:
        return None

    async def index_document(self, **kwargs: Any) -> int:
        return 1

    async def index_exists(self, index_name: str) -> bool:
        return True

    async def delete_index(self, index_name: str) -> None:
        return None

    async def delete_scope_data(self, tenant_id: str, kb_id: str) -> dict[str, int]:
        return {}


@pytest.mark.asyncio
async def test_run_stage_concurrent_preserves_order_and_parallelizes() -> None:
    """开启 concurrency > 1 时，并发执行且按原始题序产出结果，不乱序。"""

    corpus = {"doc_a": "Alpha section content for testing retrieval concurrency."}
    questions = tuple(
        EvalQuestion(
            id=f"q{i}",
            type="factual",
            query=f"question {i}",
            relevant=(AnswerUnit(document="doc_a", start=0, end=20),),
        )
        for i in range(6)
    )
    dataset = EvalDataset(k=5, questions=questions, corpus_hash="abc")

    active = 0
    max_active = 0

    async def fake_retrieve(**kwargs: Any) -> dict[str, Any]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        # 故意让靠前的题稍慢，验证输出顺序仍严格保序
        idx = int(str(kwargs["query"]).split()[-1])
        await asyncio.sleep(0.04 if idx % 2 == 0 else 0.01)
        active -= 1
        return {
            "retrieved_chunks": [
                {
                    "chunk_id": f"ck-{idx}",
                    "document_id": eval_document_id("test-conc", "structure", "doc_a"),
                    "content": corpus["doc_a"][:25],
                    "start": 0,
                    "end": 25,
                }
            ],
            "metadata": {"retrieval": {"degraded": False}},
        }

    res = await run_stage(
        "stage1",
        dataset,
        corpus,
        dataset_id="test-conc",
        isolation_backend=_DummyIsolationBackend(),
        retrieve_fn=fake_retrieve,
        concurrency=3,
    )
    assert max_active >= 2
    assert [c.id for c in res.case_scores] == [f"q{i}" for i in range(6)]
    assert res.summary.hit_at_1 == 1.0


@pytest.mark.asyncio
async def test_side_evidence_captures_judge_details_and_serializes_research_citation(
    tmp_path: Path,
) -> None:
    """RAGAS 旁证同时捕获四维裁判理由、开启两波并行，且能无损序列化 Pydantic ResearchCitation。"""

    class _DetailedJudge:
        model = "fake-detailed-judge"

        async def context_precision_detailed(
            self, *, question: str, contexts: list[str], reference: str
        ) -> tuple[float, list[dict[str, Any]]]:
            return 1.0, [{"rank": 1, "verdict": 1, "reason": "直接覆盖关键退款时效"}]

        async def context_recall_detailed(
            self, *, question: str, contexts: list[str], reference: str
        ) -> tuple[float, list[dict[str, Any]]]:
            return 1.0, [{"statement": "7 天内可退款", "attributed": 1, "reason": "切片明确写出"}]

        async def generate_reference_answer(self, question: str, contexts: list[str]) -> str:
            return "购买后 7 天内可原路退款。"

        async def faithfulness_detailed(
            self, *, question: str, contexts: list[str], response: str
        ) -> tuple[float, list[dict[str, Any]]]:
            return 1.0, [{"statement": "7 天内可原路退款", "verdict": 1, "reason": "有原文支撑"}]

        async def answer_relevancy_detailed(
            self, *, question: str, response: str
        ) -> tuple[float, dict[str, Any]]:
            return 0.92, {
                "all_noncommittal": False,
                "generated_questions": [
                    {"question": "多久内可以退款？", "noncommittal": False, "similarity": 0.92}
                ],
            }

        async def context_precision(self, **kwargs: Any) -> float:
            return 1.0

        async def context_recall(self, **kwargs: Any) -> float:
            return 1.0

    async def fake_research_retriever(_q: str) -> RetrievalBundle:
        # 故意放一个未 dump 的 Pydantic ResearchCitation，验证 write_run 绝不抛 TypeError
        return RetrievalBundle(
            contexts=["购买后 7 天内可原路退款。"],
            trace={
                "endpoint": "research",
                "route": "multihop",
                "citations": [
                    ResearchCitation(text="7天内可退", evidence_ids=["E1"], status="supported")
                ],
            },
            chunks=[{"rank": 1, "chunk_id": "ck-1", "document": "refund_doc", "char_len": 12}],
        )

    out_dir = tmp_path / "run-1"
    result = await run_multi_endpoint_side_evidence(
        cases=[
            {"id": "ragas-1", "type": "multi_hop", "question": "怎么退款", "reference": "7天内可退"}
        ],
        judge=_DetailedJudge(),  # type: ignore[arg-type]
        retrievers={"research": fake_research_retriever},
        endpoints=["research"],
        out_dir=out_dir,
        run_id="20261205T140000Z",
        concurrency=2,
        metrics_parallel=True,
    )

    assert result["status"] == "ok"
    saved = json.loads((out_dir / "results.json").read_text(encoding="utf-8"))
    case = saved["endpoints_detail"][0]["cases"][0]
    assert case["judge_details"]["context_precision"][0]["reason"] == "直接覆盖关键退款时效"
    assert case["judge_details"]["context_recall"][0]["attributed"] == 1
    assert case["judge_details"]["faithfulness"][0]["verdict"] == 1
    assert case["judge_details"]["answer_relevancy"]["generated_questions"][0]["similarity"] == 0.92
    assert case["retrieval_trace"]["citations"][0]["evidence_ids"] == ["E1"]


def test_write_run_handles_non_primitive_trace_values(tmp_path: Path) -> None:
    """write_run 遇到未转换的 Pydantic 模型兜底序列化，绝不丢失跑批产物。"""

    write_run(
        out_dir=tmp_path,
        run_id="20261205T140001Z",
        judge_model="m",
        summary={"count": 1, "scored": 1},
        results=[
            CaseResult(
                id="c1",
                type="t",
                question="q",
                cp=1.0,
                cr=1.0,
                retrieval_trace={
                    "citations": [
                        ResearchCitation(text="ok", evidence_ids=["E1"], status="supported")
                    ]
                },
            )
        ],
        status="ok",
    )
    payload = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert payload["cases"][0]["retrieval_trace"]["citations"][0]["status"] == "supported"


@pytest.mark.asyncio
async def test_side_evidence_flushes_incremental_results_while_running(tmp_path: Path) -> None:
    """RAGAS 跑批每完成一题即原子增量落盘 results.json，运行中途打开抽屉立即可见结果。"""

    first_done = asyncio.Event()
    allow_second = asyncio.Event()
    observed_mid_run: dict[str, Any] = {}

    class _SlowJudge:
        model = "fake-inc-judge"

        async def context_precision(
            self, *, question: str, contexts: list[str], reference: str
        ) -> float:
            if "第2题" in question:
                await first_done.wait()
                observed_mid_run.update(
                    json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
                )
                allow_second.set()
            return 1.0

        async def context_recall(
            self, *, question: str, contexts: list[str], reference: str
        ) -> float:
            return 1.0

    async def fake_retrieve(q: str) -> RetrievalBundle:
        return RetrievalBundle(contexts=[f"ctx for {q}"], trace={"endpoint": "retrieve"}, chunks=[])

    # 用后台监视器等待第 1 题写盘，再放行第 2 题
    async def _watch_and_release() -> None:
        for _ in range(100):
            res_path = tmp_path / "results.json"
            if res_path.is_file():
                data = json.loads(res_path.read_text(encoding="utf-8"))
                if len(data.get("cases") or []) >= 1:
                    first_done.set()
                    return
            await asyncio.sleep(0.02)
        first_done.set()

    watcher = asyncio.create_task(_watch_and_release())
    res = await run_multi_endpoint_side_evidence(
        cases=[
            {"id": "c1", "type": "factual", "question": "第1题", "reference": "r1"},
            {"id": "c2", "type": "factual", "question": "第2题", "reference": "r2"},
        ],
        judge=_SlowJudge(),  # type: ignore[arg-type]
        retrievers={"retrieve": fake_retrieve},
        endpoints=["retrieve"],
        out_dir=tmp_path,
        run_id="20261205T160000Z",
        concurrency=2,
        metrics_parallel=False,
    )
    await watcher
    assert res["status"] == "ok"
    assert len(observed_mid_run.get("cases") or []) >= 1
    assert observed_mid_run["cases"][0]["id"] == "c1"


@pytest.mark.asyncio
async def test_eval_run_cases_defaults_to_single_stage_with_cross_stage_scores(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """标准评测题目明细默认只返回最新单阶段正文，同时提供全阶段轻量 cross_stage_scores。"""

    from app.api.routes import console_eval as ce

    run_id = "20261205T160001Z-abc123"
    run_dir = tmp_path / run_id
    for st, h1 in (("stage1", 0.0), ("stage2", 1.0)):
        st_dir = run_dir / st
        st_dir.mkdir(parents=True, exist_ok=True)
        (st_dir / "results.json").write_text(
            json.dumps(
                {
                    "cases": [
                        {
                            "id": "q1",
                            "type": "factual",
                            "hit_at_1": h1,
                            "hit_at_k": 1.0,
                            "full_hit_at_k": 1.0,
                            "reciprocal_rank": 1.0 if h1 else 0.5,
                            "ndcg_at_k": 1.0,
                            "delivered_tokens": 100,
                            "latency_ms": 50.0,
                            "returned": [{"document": "doc_a", "start": 0, "end": 10}],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

    class _FakeRun:
        id = run_id
        dataset_id = "fake-ds"
        stages = ["stage1", "stage2"]
        summary_metrics: dict[str, Any] = {}

    class _FakeDB:
        async def get(self, model: Any, pk: Any) -> Any:
            if pk == run_id:
                return _FakeRun()
            return None

    monkeypatch.setattr(ce, "EVAL_SUBSYSTEM_RUNS_ROOT", tmp_path)
    monkeypatch.setattr(ce, "_load_corpus_text_map", lambda _ds: {"doc_a": "0123456789abcdef"})

    resp_default = await ce.get_eval_run_cases(
        run_id=run_id,
        stage=None,
        include_all=False,
        identity=None,  # type: ignore[arg-type]
        db=_FakeDB(),  # type: ignore[arg-type]
    )
    data = resp_default.data
    assert data is not None
    assert data["stages"] == ["stage1", "stage2"]
    assert data["active_stage"] == "stage2"
    assert list(data["stages_cases"].keys()) == ["stage2"]
    assert [row["stage"] for row in data["cross_stage_scores"]["q1"]] == ["stage1", "stage2"]

    resp_s1 = await ce.get_eval_run_cases(
        run_id=run_id,
        stage="stage1",
        include_all=False,
        identity=None,  # type: ignore[arg-type]
        db=_FakeDB(),  # type: ignore[arg-type]
    )
    assert resp_s1.data is not None
    assert resp_s1.data["active_stage"] == "stage1"
    assert list(resp_s1.data["stages_cases"].keys()) == ["stage1"]


def test_compact_materials_by_support_prefers_multi_point_consensus() -> None:
    """点内保主证、层内拼共识：要点内高分独有桥接证不被共享低分挤出第 1 层，层内跨要点共识仍优先。"""

    from app.services.research.evidence import compact_materials_by_support
    from app.services.research.state import SUPPORT_SUPPORTED, PointVerdict

    materials = [
        {"chunk_id": "coupon", "rerank_score": 0.99},  # E1: 仅支撑 A3
        {"chunk_id": "shipping", "rerank_score": 0.95},  # E2: 同时支撑 A1 与 A2
        {"chunk_id": "bridge", "rerank_score": 0.98},  # E3: 仅支撑 A1，但比 E2 更贴合 A1
        {"chunk_id": "tail", "rerank_score": 0.70},  # E4: A3 次要证据
    ]
    coverage = [
        PointVerdict(point_id="A1", status=SUPPORT_SUPPORTED, evidence_ids=("E2", "E3")),
        PointVerdict(point_id="A2", status=SUPPORT_SUPPORTED, evidence_ids=("E2",)),
        PointVerdict(point_id="A3", status=SUPPORT_SUPPORTED, evidence_ids=("E1", "E4")),
    ]

    reordered, _rounds, remapped, tier1_count = compact_materials_by_support(
        materials=materials,
        material_rounds=[1, 1, 1, 1],
        coverage=coverage,
    )
    assert tier1_count == 4
    # 第 1 层各要点分别取主证：A1→bridge(0.98), A2→shipping(0.95, count=2), A3→coupon(0.99)
    # 同层内先按 support_count 降序、再按 rerank_score 降序：shipping > coupon > bridge，三者均在第 1 层！
    assert [m["chunk_id"] for m in reordered[:3]] == ["shipping", "coupon", "bridge"]
    assert reordered[3]["chunk_id"] == "tail"
    assert remapped[1].evidence_ids == ("E1",)


@pytest.mark.asyncio
async def test_rewrite_ineffective_denoise_downgrades_to_expand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """假去噪（把噪声工单压成超长分号关键词汤）自动降级为 expand，真正去噪保持 denoise。"""

    from app.services.query import rewrite as rw

    responses = [
        rw.QueryRewrite(
            intent="search",
            action="denoise",
            query="NG-420 Pro BGP会话震荡与跳闸处理；NG-410置换名额；SLA违约抵扣券申领；隔月发票抬头错误重开税务流程与双审出票时限",
        ),
        rw.QueryRewrite(
            intent="search",
            action="denoise",
            query="隔月发票抬头错误红冲重开流程与双审出票时限",
        ),
    ]

    class _FakeProvider:
        async def chat_structured(self, *_args: Any, **_kwargs: Any) -> Any:
            return responses.pop(0)

    async def _fake_get_provider(_scene: str) -> Any:
        return _FakeProvider()

    import app.providers.llm as llm_mod

    monkeypatch.setattr(llm_mod, "get_llm_provider", _fake_get_provider)

    noisy_ticket = (
        "【跨部门工单】华东厂区 NG-420 Pro BGP 震荡刚处理完，采购部还在吵 NG-410 置换名额，"
        "顺便核对完毕遥测配额。最后帮问个财务小事：上个月发票抬头写错要隔月重开怎么走流程？"
    )
    bad = await rw.rewrite_query(query=noisy_ticket)
    assert bad.action == rw.ACTION_EXPAND

    good = await rw.rewrite_query(query=noisy_ticket)
    assert good.action == rw.ACTION_DENOISE
    assert good.query == "隔月发票抬头错误红冲重开流程与双审出票时限"


@pytest.mark.asyncio
async def test_plan_node_retries_once_on_illegal_output() -> None:
    """plan_node 遇 _IllegalOutput 附纠错提示重试 1 次：成功即放行，仍非法则按契约抛 50003。"""

    from app.core.exceptions import AppError, ErrorCode
    from app.services.research.nodes import ResearchRuntime, plan_node
    from app.services.research.state import ResearchLimits

    prompts_seen: list[str] = []

    def _make_runtime(script: list[dict[str, Any]]) -> ResearchRuntime:
        seq = list(script)

        class _FakeProvider:
            async def chat_structured(
                self, _schema: Any, *, system: str, user: str
            ) -> dict[str, Any]:
                prompts_seen.append(user)
                return seq.pop(0)

        async def _factory() -> Any:
            return _FakeProvider()

        async def _dummy_search(_q: str) -> list[dict[str, Any]]:
            return []

        return ResearchRuntime(
            llm_factory=_factory,
            search=_dummy_search,
            clock=lambda: 0.0,
            limits=ResearchLimits(max_model_calls=5),
        )

    # 场景 1：首轮 queries 为空触发 _IllegalOutput，第 2 轮返回合法 direct 规划 → 成功
    rt_ok = _make_runtime(
        [
            {"intent": "search", "route": "direct", "points": ["隔月重开发票流程"], "queries": []},
            {
                "intent": "search",
                "route": "direct",
                "points": ["隔月重开发票流程"],
                "queries": [{"point": 1, "query": "隔月发票抬头错误红冲重开流程"}],
                "rewritten_query": "隔月发票抬头错误红冲重开流程",
            },
        ]
    )
    out = await plan_node(
        {"query": "【工单】隔月发票抬头写错怎么重开？", "tenant_id": "t1", "model_calls": 0},
        {"configurable": {"runtime": rt_ok}},
    )
    assert out["route"] == "direct"
    assert out["model_calls"] == 2
    assert out["rewritten_query"] == "隔月发票抬头错误红冲重开流程"
    assert len(prompts_seen) == 2 and "格式纠错" in prompts_seen[1]

    # 场景 2：重试后仍非法 → 按契约抛 50003
    rt_fail = _make_runtime(
        [
            {"intent": "search", "route": "parallel", "points": ["A"], "queries": []},
            {
                "intent": "search",
                "route": "parallel",
                "points": ["A"],
                "queries": [{"point": 9, "query": "x"}],
            },
        ]
    )
    with pytest.raises(AppError) as caught:
        await plan_node(
            {"query": "test", "tenant_id": "t1", "model_calls": 0},
            {"configurable": {"runtime": rt_fail}},
        )
    assert caught.value.code is ErrorCode.MODEL_CALL_FAILED


@pytest.mark.asyncio
async def test_rerun_eval_stages_and_delete_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """按阶段单独重跑仅清空目标阶段缓存并触发 resume；运行中任务禁止重跑与删除。"""

    from app.api.routes import console_eval as ce
    from app.core.exceptions import AppError
    from app.models.eval_run import EvalRunStatus, EvalRunType

    run_id = "20261205T170000Z-abc123"
    run_dir = tmp_path / run_id
    for st in ("stage6", "stage7"):
        (run_dir / st).mkdir(parents=True, exist_ok=True)
        (run_dir / st / "results.json").write_text("{}", encoding="utf-8")

    class _FakeRun:
        id = run_id
        dataset_id = "golden-v1"
        run_type = EvalRunType.LADDER
        stages = ["stage6", "stage7"]
        status = EvalRunStatus.OK
        error: str | None = None
        finished_at: Any = None
        hatchet_run_id: str | None = None
        config_snapshot: dict[str, Any] = {}
        comparability_key: dict[str, Any] = {}
        budget_estimate: Any = None
        progress: Any = None
        summary_metrics: Any = None
        is_baseline = False
        artifact_path: str | None = None
        created_by: str | None = "admin"
        created_at: Any = None
        started_at: Any = None

    fake_run = _FakeRun()
    deleted_rows: list[Any] = []
    dispatched: list[tuple[str, bool]] = []
    after_commits: list[Any] = []

    class _FakeDB:
        async def get(self, _model: Any, pk: Any) -> Any:
            return fake_run if pk == run_id else None

        async def delete(self, obj: Any) -> None:
            deleted_rows.append(obj)

    class _FakeTx:
        def after_commit(self, fn: Any) -> None:
            after_commits.append(fn)

    async def _fake_commit(_db: Any) -> None:
        return None

    async def _fake_dispatch(_row: Any, *, run_id: str, resume: bool = False) -> None:
        dispatched.append((run_id, resume))

    monkeypatch.setattr(ce, "EVAL_SUBSYSTEM_RUNS_ROOT", tmp_path)
    monkeypatch.setattr(ce, "async_commit_now", _fake_commit)
    monkeypatch.setattr(ce, "_dispatch_eval_run_and_persist_id", _fake_dispatch)

    # 1. 重跑 stage7：仅清除 stage7 目录，保留 stage6 缓存，并以 resume=True 投递
    resp = await ce.rerun_eval_run_stages(
        body=ce.RerunStagesRequest(stages=["stage7"]),
        run_id=run_id,
        identity=None,  # type: ignore[arg-type]
        db=_FakeDB(),  # type: ignore[arg-type]
        tx=_FakeTx(),  # type: ignore[arg-type]
    )
    assert resp.data is not None
    assert (run_dir / "stage6").is_dir()
    assert not (run_dir / "stage7").exists()
    assert dispatched == [(run_id, True)]
    assert fake_run.status == EvalRunStatus.QUEUED

    # 2. 排队/运行中不可删除，也不可再次重跑
    with pytest.raises(AppError):
        await ce.delete_eval_run(
            run_id=run_id,
            identity=None,  # type: ignore[arg-type]
            db=_FakeDB(),  # type: ignore[arg-type]
            tx=_FakeTx(),  # type: ignore[arg-type]
        )
    with pytest.raises(AppError):
        await ce.rerun_eval_run_stages(
            body=ce.RerunStagesRequest(stages=["stage6"]),
            run_id=run_id,
            identity=None,  # type: ignore[arg-type]
            db=_FakeDB(),  # type: ignore[arg-type]
            tx=_FakeTx(),  # type: ignore[arg-type]
        )

    # 3. 终态可删除并清理磁盘产物
    fake_run.status = EvalRunStatus.OK
    del_resp = await ce.delete_eval_run(
        run_id=run_id,
        identity=None,  # type: ignore[arg-type]
        db=_FakeDB(),  # type: ignore[arg-type]
        tx=_FakeTx(),  # type: ignore[arg-type]
    )
    assert del_resp.data == {"run_id": run_id, "deleted": True}
    assert deleted_rows == [fake_run]
    for cb in after_commits:
        await cb()
    assert not run_dir.exists()

    # 4. RAGAS 删除守卫：running 拒绝、ok 删除目录
    se_root = tmp_path / "se"
    se_id = "20261205T170001Z"
    se_dir = se_root / se_id
    se_dir.mkdir(parents=True)
    (se_dir / "status.json").write_text(json.dumps({"status": "running"}), encoding="utf-8")
    monkeypatch.setattr(ce, "RUNS_ROOT", se_root)

    with pytest.raises(AppError):
        await ce.delete_side_evidence_run(
            run_id=se_id,
            identity=None,  # type: ignore[arg-type]
        )
    (se_dir / "status.json").write_text(json.dumps({"status": "ok"}), encoding="utf-8")
    se_del = await ce.delete_side_evidence_run(
        run_id=se_id,
        identity=None,  # type: ignore[arg-type]
    )
    assert se_del.data == {"run_id": se_id, "deleted": True}
    assert not se_dir.exists()


def test_ragas_hard_v1_scope_routing_and_dataset_integrity() -> None:
    """ragas-hard-v1 指向 114 篇高干扰语料并自动路由至 hard-distractor-v1 隔离库与 ES 索引，90 题均含参考答案。"""

    from app.eval.registry import get_builtin_dataset
    from app.services.side_evidence_run import _preferred_eval_scopes_for_dataset

    spec = get_builtin_dataset("ragas-hard-v1")
    assert spec is not None
    assert spec.track == "ragas"
    assert spec.is_available() is True

    hard_scopes = _preferred_eval_scopes_for_dataset("ragas-hard-v1")
    assert hard_scopes[0] == (
        "eval-hard-distractor-v1-structure",
        "rag_chunks_eval_hard-distractor-v1_structure",
    )
    golden_scopes = _preferred_eval_scopes_for_dataset("ragas-complex-v1")
    assert golden_scopes[0] == (
        "eval-golden-v1-structure",
        "rag_chunks_eval_golden-v1_structure",
    )

    payload = json.loads(spec.questions_path.read_text(encoding="utf-8"))
    questions = payload.get("questions") or []
    assert len(questions) == 90
    ids = {q["id"] for q in questions}
    assert len(ids) == 90
    slices = {q["slice"] for q in questions}
    assert {
        "rewrite_target",
        "decompose_target",
        "sequential_multihop",
        "core_regression",
    } <= slices
    for q in questions:
        assert isinstance(q.get("query"), str) and len(q["query"].strip()) >= 8
        assert isinstance(q.get("reference"), str) and len(q["reference"].strip()) >= 20
