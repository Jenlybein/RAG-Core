"""#269 (T5): 受控 Research v2 有界证据图谱状态机与引用块合成器单测。

按 TDD 垂直切片覆盖公共边界：
1. 并发会话读锁、`(section_id, section_part)` 跨段去重、中性 `kb_context` 透传与 `research_retrieve` 评测入口；
2. 校准后的引用块合成器（200 字、收窄冲突裁决、清除 `_AttemptFailed` 残留）；
3. `route="direct"` 快路径（2 次 LLM 调用）与带 `depends_on` 依赖边的 DAG 规划；
4. 同轮轮转共识融合、2~3 跳 `extracted_fact` 桥接补证、全量未支撑要点重判、22,000 字优先级配额渲染与 Tier 1→Tier 2 支撑优先重排。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from app.providers.llm.base import LLMProvider
from app.services import research, research_gate
from app.services.research_limits import DEFAULT_RESEARCH_LIMITS, ResearchLimits, StopReason
from app.services.retrieval_options import RetrievalOptions

TENANT = "tenant_v2"


class _ScriptedLLM(LLMProvider):
    def __init__(self, *responses: object) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []
        self.systems: list[str] = []
        self.prompts: list[str] = []

    async def chat_structured(self, schema: Any, *, system: str, user: str) -> Any:
        self.calls.append(schema.__name__)
        self.systems.append(system)
        self.prompts.append(user)
        if not self._responses:
            raise AssertionError(f"预置输出用完了：还有一次 {schema.__name__} 没有应答")
        item = self._responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def chat_json(self, *, system: str, user: str) -> dict[str, Any]:
        raise AssertionError("Research 只走结构化输出")


def _factory(llm: LLMProvider):
    async def _get() -> LLMProvider:
        return llm

    return _get


def _row(
    key: str,
    *,
    section_id: str | None = None,
    section_part: int | None = None,
    content: str | None = None,
    document_id: str | None = None,
    score: float = 0.9,
    rerank_score: float | None = None,
    title: str = "技术手册",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "document_id": document_id or f"doc-{key}",
        "chunk_id": f"chunk-{key}",
        "kb_id": "kb-a",
        "title": title,
        "content": content if content is not None else f"{key} 的正文内容。",
        "score": score,
        "section_id": section_id if section_id is not None else f"section-{key}",
        "heading_path": f"目录 > {key}",
    }
    if section_part is not None:
        row["section_part"] = section_part
    if rerank_score is not None:
        row["rerank_score"] = rerank_score
    return row


# ─────────────────────────────────────────────────────────────── Slice 1: 去重、会话锁与评测入口


def test_material_key_distinguishes_section_parts_and_falls_back_to_chunk_id() -> None:
    """长文档同一 section_id 的不同 section_part 必须视为不同材料，无 section_id 回退 chunk_id。"""

    part0_implicit = {"section_id": "sec-long", "chunk_id": "c-0"}
    part0_explicit = {"section_id": "sec-long", "section_part": 0, "chunk_id": "c-0b"}
    part1 = {"section_id": "sec-long", "section_part": 1, "chunk_id": "c-1"}
    no_section = {"section_id": None, "chunk_id": "c-only"}
    empty = {}

    assert research.material_key(part0_implicit) == research.material_key(part0_explicit)
    assert research.material_key(part0_explicit) != research.material_key(part1)
    assert research.material_key(no_section) == "c-only"
    assert research.material_key(empty) == ""


@pytest.mark.asyncio
async def test_cross_part_followup_material_is_not_dropped_as_duplicate() -> None:
    """首轮命中某长节 part 0、补证命中同一节 part 1 时，两段都必须进入最终材料池。"""

    part0 = _row("p0", section_id="sec-long", section_part=0, content="第 0 段内容。")
    part1 = _row("p1", section_id="sec-long", section_part=1, content="第 1 段补充阈值 500ms。")

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        if sub_query == "查首段":
            return [part0]
        if sub_query == "查阈值":
            return [part1]
        return []

    llm = _ScriptedLLM(
        {
            "points": ["首段规则", "补充阈值"],
            "queries": [
                {"point": 1, "query": "查首段"},
                {"point": 2, "query": "查首段"},
            ],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "none", "materials": []},
            ],
            "queries": [{"point": 2, "query": "查阈值"}],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "supported", "materials": [2]},
            ],
            "queries": [],
        },
        {
            "blocks": [
                {
                    "text": "首段规则见 E1，补充阈值为 500ms。",
                    "kind": "supported",
                    "primary": [1, 2],
                }
            ]
        },
    )

    outcome = await research.run_research(
        query="首段规则与补充阈值是什么",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert [m["chunk_id"] for m in outcome.materials] == ["chunk-p0", "chunk-p1"]
    assert outcome.gaps == ()
    assert outcome.stop_reason is StopReason.EVIDENCE_COMPLETE


@pytest.mark.asyncio
async def test_research_retrieve_serializes_db_reads_passes_kb_context_and_skips_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`research_retrieve` 串行化并发子查询对共享 AsyncSession 的读调用、透传中性 kb_context，且 write_trace=False 不写库。"""

    in_flight = 0
    max_concurrent_db_reads = 0

    class _ConcurrentDetectSession:
        async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            nonlocal in_flight, max_concurrent_db_reads
            in_flight += 1
            max_concurrent_db_reads = max(max_concurrent_db_reads, in_flight)
            await asyncio.sleep(0.02)
            in_flight -= 1
            return SimpleNamespace(all=lambda: [], scalars=lambda: SimpleNamespace(all=lambda: []))

    async def _fake_visible_kb(_db: Any, kb_id: str, *, tenant_id: str) -> Any:
        return SimpleNamespace(
            id=kb_id,
            tenant_id=tenant_id,
            name="运维排障手册",
            description="包含网关与数据库告警处置规范",
            settings={},
        )

    async def _fake_kernel(db: Any, **kwargs: Any) -> Any:
        # 模拟并发子查询同时经共享 db 做回表查询
        await db.execute("SELECT 1")
        q = kwargs["query"]
        on_rerank_meta = SimpleNamespace(applied=True, calls=1)
        return SimpleNamespace(
            chunks=[_row(q, content=f"{q} 命中内容")],
            degraded_reason=None,
            rerank=on_rerank_meta,
        )

    trace_called = False

    async def _boom_trace(*_args: Any, **_kwargs: Any) -> None:
        nonlocal trace_called
        trace_called = True

    monkeypatch.setattr(
        "app.repositories.knowledge_base_repository.get_by_id_for_tenant", _fake_visible_kb
    )
    monkeypatch.setattr(research_gate, "retrieve_kernel", _fake_kernel)
    monkeypatch.setattr(research_gate, "record_retrieval_trace", _boom_trace)
    monkeypatch.setattr(research_gate, "metered_rerank_calls", lambda _r: 1)

    llm = _ScriptedLLM(
        {
            "points": ["网关告警", "数据库告警"],
            "queries": [
                {"point": 1, "query": "q1"},
                {"point": 2, "query": "q2"},
            ],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "supported", "materials": [2]},
            ],
            "queries": [],
        },
        {
            "blocks": [
                {"text": "两项告警均已查明。", "kind": "supported", "primary": [1, 2]},
            ]
        },
    )

    reranks = 0

    def _on_rerank() -> None:
        nonlocal reranks
        reranks += 1

    options = RetrievalOptions(
        mode="hybrid",
        top_k=5,
        rerank=True,
        fold_to_sections=True,
        expand_table_rows=True,
        max_unit_chars=4000,
    )

    data = await research_gate.research_retrieve(
        _ConcurrentDetectSession(),  # type: ignore[arg-type]
        tenant_id=TENANT,
        kb_ids=["kb-a"],
        query="网关和数据库告警怎么处置",
        options=options,
        limits=ResearchLimits(),
        llm_factory=_factory(llm),
        on_rerank=_on_rerank,
        write_trace=False,
    )

    assert max_concurrent_db_reads == 1, "共享异步会话读必须被锁串行化"
    assert trace_called is False, "write_trace=False 不得写归属索引"
    assert reranks == 2
    assert "运维排障手册（包含网关与数据库告警处置规范）" in llm.prompts[0]
    assert data.answer is not None
    assert data.metadata.stop_reason is StopReason.EVIDENCE_COMPLETE


# ─────────────────────────────────────────────────────────────── Slice 2: 引用块合成器校准与拒答收敛


def test_finalizer_budget_and_block_limit_are_upgraded() -> None:
    """合成器材料预算提升至 22,000 字，提示词放宽单块长度至 200 字以支持多条件汇总/推导。"""

    from app.services import citation_blocks

    assert citation_blocks.MAX_FINALIZER_MATERIAL_CHARS == 22000
    assert "200 字" in citation_blocks.FINALIZER_SYSTEM


def test_multi_source_block_allows_normal_domain_zhun_wording_but_rejects_adjudication() -> None:
    """多来源块里的正常业务措辞（如「以银行实际到账时间为准」）不再误杀；明确冲突裁决照常拦截。"""

    from app.services.citation_blocks import (
        REJECTED_CONFLICT_ADJUDICATED,
        AnswerRejected,
        finalize_answer,
    )

    materials = [
        _row("a", document_id="doc-a", content="退款审批在 3 个工作日内完成。"),
        _row("b", document_id="doc-b", content="资金入账周期以银行实际到账时间为准。"),
    ]

    # 正常业务措辞（虽引两份文档、含「为准」）不应被误判为冲突裁决
    for benign in (
        "退款审批需 3 个工作日，具体入账以银行实际到账时间为准。",
        "物流妥投周期以实际签收时间为准，保价赔付按原单价结算。",
    ):
        out = finalize_answer(
            {"blocks": [{"text": benign, "kind": "supported", "primary": [1, 2]}]},
            materials=materials,
        )
        assert out.answer is not None
        assert out.citations[0].evidence_ids == ("E1", "E2")

    # 真正的跨文档单边裁决必须继续被拦下
    for adjudicated in (
        "以《退款政策》为准：3 个工作日内到账。",
        "应以新版文档为准。",
        "《退款政策》更权威。",
        "优先采信运维手册的说法。",
        "以后者说法为准。",
    ):
        with pytest.raises(AnswerRejected) as caught:
            finalize_answer(
                {
                    "blocks": [
                        {
                            "text": adjudicated,
                            "kind": "supported",
                            "primary": [1],
                            "supporting": [2],
                        }
                    ]
                },
                materials=materials,
            )
        assert caught.value.reason == REJECTED_CONFLICT_ADJUDICATED


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bad_finalizer_output", "expected_reason"),
    [
        ({"blocks": []}, "no usable answer block"),
        ({"not_blocks": "oops"}, "malformed answer output"),
    ],
    ids=["empty_blocks", "malformed_output"],
)
async def test_structural_rejection_falls_back_to_null_answer_instead_of_50003(
    bad_finalizer_output: dict[str, Any],
    expected_reason: str,
) -> None:
    """合成器结构拒绝（空块/格式畸形）必须干净回落 answer=None + 完整材料，不再泄漏 _AttemptFailed 成 50003。"""

    async def _search(_sub_query: str) -> list[dict[str, Any]]:
        return [_row("a", content="退款 3 个工作日到账。")]

    llm = _ScriptedLLM(
        {
            "points": ["退款时限", "所需材料"],
            "queries": [
                {"point": 1, "query": "查退款时限"},
                {"point": 2, "query": "查所需材料"},
            ],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "none", "materials": []},
            ],
            "queries": [],
        },
        bad_finalizer_output,
    )

    outcome = await research.run_research(
        query="退款时限与所需材料",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=ResearchLimits(max_followup_rounds=0, max_model_calls=4),
    )

    assert outcome.answer is None
    assert outcome.citations == ()
    assert outcome.answer_rejected_reason == expected_reason
    assert [m["chunk_id"] for m in outcome.materials] == ["chunk-a"]
    assert outcome.gaps == ("A2",)


# ─────────────────────────────────────────────────────────────── Slice 3: direct 快路径与 DAG 规划


@pytest.mark.asyncio
async def test_direct_route_fast_path_uses_only_two_llm_calls_and_rewritten_query() -> None:
    """route="direct" 单事实问题跳过独立判定与补证，仅 2 次模型调用，并如实反推 A1 覆盖。"""

    called_queries: list[str] = []

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        called_queries.append(sub_query)
        return [_row("sla", content="VIP 客户工单首响时限为 15 分钟。")]

    llm = _ScriptedLLM(
        {
            "intent": "search",
            "route": "direct",
            "points": [{"text": "VIP 工单首响时限", "depends_on": []}],
            "queries": [{"point": 1, "query": "原句查询"}],
            "rewritten_query": "VIP 客户工单首响时限 SLA",
        },
        {
            "blocks": [
                {"text": "VIP 客户工单首响时限为 15 分钟。", "kind": "supported", "primary": [1]}
            ]
        },
    )

    outcome = await research.run_research(
        query="我们 VIP 客户提了单子到底多久必须首响啊？",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert llm.calls == ["ResearchPlan", "AnswerOut"]
    assert outcome.model_calls == 2
    assert outcome.searches == 1
    assert called_queries == ["VIP 客户工单首响时限 SLA"]
    assert outcome.followup_rounds == 0
    assert outcome.stop_reason is StopReason.EVIDENCE_COMPLETE
    assert outcome.evidence_state == "complete"
    assert outcome.gaps == ()
    assert [(v.point_id, v.status, v.evidence_ids) for v in outcome.coverage] == [
        ("A1", "supported", ("E1",))
    ]
    assert outcome.answer is not None and "15 分钟" in outcome.answer


@pytest.mark.asyncio
async def test_direct_route_empty_materials_stops_honestly_with_gap() -> None:
    """route="direct" 检索为空时直接落 A1=none、answer=None、NO_NEW_EVIDENCE（仅 1 次 LLM 调用）。"""

    async def _search(_sub_query: str) -> list[dict[str, Any]]:
        return []

    llm = _ScriptedLLM(
        {
            "intent": "search",
            "route": "direct",
            "points": ["量子加密退费规则"],
            "queries": [{"point": 1, "query": "量子加密退费规则"}],
        }
    )

    outcome = await research.run_research(
        query="量子加密退费规则是什么",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert llm.calls == ["ResearchPlan"]
    assert outcome.model_calls == 1
    assert outcome.searches == 1
    assert outcome.answer is None
    assert outcome.stop_reason is StopReason.NO_NEW_EVIDENCE
    assert outcome.evidence_state == "missing"
    assert outcome.gaps == ("A1",)
    assert [(v.point_id, v.status) for v in outcome.coverage] == [("A1", "none")]


@pytest.mark.asyncio
async def test_direct_route_insufficient_finalizer_marks_point_none() -> None:
    """route="direct" 捞到无关材料、合成器只给出 insufficient 块时，如实落 A1=none 与 NO_NEW_EVIDENCE。"""

    async def _search(_sub_query: str) -> list[dict[str, Any]]:
        return [_row("noise", content="这是一段无关的常规公告。")]

    llm = _ScriptedLLM(
        {
            "intent": "search",
            "route": "direct",
            "points": ["跨境税率上限"],
            "queries": [{"point": 1, "query": "跨境税率上限"}],
        },
        {
            "blocks": [
                {"text": "未找到跨境税率上限的说明。", "kind": "insufficient"},
            ]
        },
    )

    outcome = await research.run_research(
        query="跨境税率上限是多少",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert llm.calls == ["ResearchPlan", "AnswerOut"]
    assert outcome.model_calls == 2
    assert outcome.gaps == ("A1",)
    assert outcome.evidence_state == "missing"
    assert outcome.stop_reason is StopReason.NO_NEW_EVIDENCE
    assert outcome.answer is not None and "材料不足" in outcome.answer


@pytest.mark.asyncio
async def test_direct_route_rejected_answer_sets_unknown_coverage_and_non_complete_stop_reason() -> (
    None
):
    """route="direct" 捞到材料但合成器触发 AnswerRejected 时，coverage 诚实记为 unknown 且不虚报 EVIDENCE_COMPLETE。"""

    async def _search(_sub_query: str) -> list[dict[str, Any]]:
        return [_row("sla", content="VIP 客户工单首响时限为 15 分钟。")]

    llm = _ScriptedLLM(
        {
            "intent": "search",
            "route": "direct",
            "points": ["VIP 工单首响时限"],
            "queries": [{"point": 1, "query": "VIP 工单首响时限"}],
        },
        # 合成器返回空 blocks 触发 AnswerRejected
        {"blocks": []},
    )

    outcome = await research.run_research(
        query="VIP 工单首响时限是多久",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert llm.calls == ["ResearchPlan", "AnswerOut"]
    assert outcome.model_calls == 2
    assert outcome.answer is None
    assert outcome.citations == ()
    assert outcome.answer_rejected_reason == "no usable answer block"
    assert outcome.evidence_state == "missing"
    assert [m["chunk_id"] for m in outcome.materials] == ["chunk-sla"]
    assert [(v.point_id, v.status, v.evidence_ids) for v in outcome.coverage] == [
        ("A1", "unknown", ())
    ]
    assert outcome.gaps == ()
    assert outcome.stop_reason is StopReason.NO_NEW_EVIDENCE


@pytest.mark.asyncio
async def test_parallel_plan_runs_four_root_queries_under_default_limits() -> None:
    """默认 v2 预算 max_first_round_queries=4 下，4 实体并行题首轮全部执行不被截断成 3 条。"""

    called: list[str] = []

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        called.append(sub_query)
        return [_row(sub_query, content=f"{sub_query} 参数明细。")]

    llm = _ScriptedLLM(
        {
            "route": "parallel",
            "points": [
                {"text": "机型 A 规格", "depends_on": []},
                {"text": "机型 B 规格", "depends_on": []},
                {"text": "机型 C 规格", "depends_on": []},
                {"text": "机型 D 规格", "depends_on": []},
            ],
            "queries": [
                {"point": 1, "query": "机型A"},
                {"point": 2, "query": "机型B"},
                {"point": 3, "query": "机型C"},
                {"point": 4, "query": "机型D"},
            ],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "supported", "materials": [2]},
                {"point": 3, "status": "supported", "materials": [3]},
                {"point": 4, "status": "supported", "materials": [4]},
            ],
            "queries": [],
        },
        {
            "blocks": [
                {"text": "四款机型规格已汇总。", "kind": "supported", "primary": [1, 2, 3, 4]},
            ]
        },
    )

    outcome = await research.run_research(
        query="对比机型 A、B、C、D 的规格参数",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert called == ["机型A", "机型B", "机型C", "机型D"]
    assert outcome.searches == 4
    assert outcome.stop_reason is StopReason.EVIDENCE_COMPLETE


@pytest.mark.asyncio
async def test_multihop_plan_only_executes_dependency_free_root_queries_in_round_one() -> None:
    """DAG 规划在首轮只执行无依赖根要点，下游依赖要点不在首轮盲搜。"""

    called: list[str] = []

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        called.append(sub_query)
        if sub_query == "错误码 E-4091 对应模块":
            return [_row("m1", content="错误码 E-4091 属于 SettleGateway 模块。")]
        if sub_query == "SettleGateway 重试次数上限":
            return [_row("m2", content="SettleGateway 最大重试 3 次。")]
        return []

    llm = _ScriptedLLM(
        {
            "route": "multihop",
            "points": [
                {"text": "定位错误码 E-4091 对应模块", "depends_on": []},
                {"text": "查询该模块的重试次数上限", "depends_on": [1]},
            ],
            "queries": [
                {"point": 1, "query": "错误码 E-4091 对应模块"},
                {"point": 2, "query": "盲搜下游"},
            ],
        },
        {
            "points": [
                {
                    "point": 1,
                    "status": "supported",
                    "materials": [1],
                    "extracted_fact": "E-4091 对应 SettleGateway",
                },
                {"point": 2, "status": "none", "materials": []},
            ],
            "queries": [
                {"point": 2, "query": "SettleGateway 重试次数上限", "reason": "bridge_hop"}
            ],
        },
        {
            "points": [
                {
                    "point": 1,
                    "status": "supported",
                    "materials": [1],
                    "extracted_fact": "E-4091 对应 SettleGateway",
                },
                {
                    "point": 2,
                    "status": "supported",
                    "materials": [2],
                    "extracted_fact": "最大重试 3 次",
                },
            ],
            "queries": [],
        },
        {
            "blocks": [
                {
                    "text": "E-4091 属于 SettleGateway，最大重试 3 次。",
                    "kind": "supported",
                    "primary": [1, 2],
                }
            ]
        },
    )

    outcome = await research.run_research(
        query="错误码 E-4091 对应的模块最多重试几次",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert "盲搜下游" not in called
    assert called == ["错误码 E-4091 对应模块", "SettleGateway 重试次数上限"]
    assert outcome.points[0].depends_on == ()
    assert outcome.points[1].depends_on == ("A1",)
    assert outcome.coverage[0].extracted_fact == "E-4091 对应 SettleGateway"
    assert outcome.coverage[1].extracted_fact == "最大重试 3 次"
    assert outcome.stop_reason is StopReason.EVIDENCE_COMPLETE


# ─────────────────────────────────────────────────────────────── Slice 4: 轮转共识融合、多跳桥接、优先级渲染与支撑优先重排


@pytest.mark.asyncio
async def test_parallel_round_uses_round_robin_consensus_and_rerank_fusion() -> None:
    """同轮多查询合并按轮转 + 跨流共识度 + 重排分排序，避免首条查询的低分噪声挤占前排。"""

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        if sub_query == "q1":
            return [
                _row("noise1", rerank_score=0.30, score=0.50),
                _row("shared", rerank_score=0.80, score=0.80),
                _row("tail1", rerank_score=0.10, score=0.10),
            ]
        if sub_query == "q2":
            return [
                _row("hit2", rerank_score=0.95, score=0.95),
                _row("shared", rerank_score=0.88, score=0.85),
            ]
        return []

    llm = _ScriptedLLM(
        {
            "route": "parallel",
            "points": ["方面1", "方面2"],
            "queries": [
                {"point": 1, "query": "q1"},
                {"point": 2, "query": "q2"},
            ],
        },
        # 预算=1 次模型调用：停在首轮检索后直接检验融合后材料池顺序（未触发支撑重排）
    )

    outcome = await research.run_research(
        query="测试轮转共识融合",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=ResearchLimits(max_model_calls=1, max_followup_rounds=0),
    )

    assert outcome.stop_reason is StopReason.BUDGET_EXHAUSTED
    # 第 1 轮轮转候选：{noise1 (consensus=1, rr=0.30), hit2 (consensus=1, rr=0.95)} → hit2 在前
    # 第 2 轮轮转候选：{shared (consensus=2, rr=0.88)} → shared
    # 第 3 轮轮转候选：{tail1}
    assert [m["chunk_id"] for m in outcome.materials] == [
        "chunk-hit2",
        "chunk-noise1",
        "chunk-shared",
        "chunk-tail1",
    ]


@pytest.mark.asyncio
async def test_three_hop_bridge_chain_runs_two_followup_rounds_within_five_llm_calls() -> None:
    """3 跳串行多跳链 A1 → A2 → A3：默认预算（max_followup_rounds=2, max_model_calls=5）跑满两轮桥接补证并输出完整引用块。"""

    called: list[str] = []

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        called.append(sub_query)
        mapping = {
            "E-9001 归属服务": [_row("hop1", content="E-9001 由 BillingCore 抛出。")],
            "BillingCore 触发的熔断器": [
                _row("hop2", content="BillingCore 超限后触发 Breaker-B7。")
            ],
            "Breaker-B7 恢复冷却时长": [_row("hop3", content="Breaker-B7 冷却时长为 120 秒。")],
        }
        return mapping.get(sub_query, [])

    llm = _ScriptedLLM(
        # Call 1: Plan
        {
            "route": "multihop",
            "points": [
                {"text": "查 E-9001 归属服务", "depends_on": []},
                {"text": "查该服务触发的熔断器", "depends_on": ["A1"]},
                {"text": "查该熔断器的恢复冷却时长", "depends_on": ["A2"]},
            ],
            "queries": [{"point": 1, "query": "E-9001 归属服务"}],
        },
        # Call 2: Judge 1 (A1 supported + extracted_fact → bridge query for A2)
        {
            "points": [
                {
                    "point": 1,
                    "status": "supported",
                    "materials": [1],
                    "extracted_fact": "E-9001 归属 BillingCore",
                },
                {"point": 2, "status": "none", "materials": []},
                {"point": 3, "status": "none", "materials": []},
            ],
            "queries": [{"point": 2, "query": "BillingCore 触发的熔断器", "reason": "bridge_hop"}],
        },
        # Call 3: Rejudge 1 (A2 supported + extracted_fact → bridge query for A3)
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {
                    "point": 2,
                    "status": "supported",
                    "materials": [2],
                    "extracted_fact": "触发 Breaker-B7",
                },
                {"point": 3, "status": "none", "materials": []},
            ],
            "queries": [{"point": 3, "query": "Breaker-B7 恢复冷却时长", "reason": "bridge_hop"}],
        },
        # Call 4: Rejudge 2 (A3 supported)
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "supported", "materials": [2]},
                {
                    "point": 3,
                    "status": "supported",
                    "materials": [3],
                    "extracted_fact": "冷却时长 120 秒",
                },
            ],
            "queries": [],
        },
        # Call 5: Finalizer
        {
            "blocks": [
                {
                    "text": "E-9001 归属 BillingCore，触发 Breaker-B7，冷却时长 120 秒。",
                    "kind": "supported",
                    "primary": [1, 2, 3],
                }
            ]
        },
    )

    outcome = await research.run_research(
        query="E-9001 报错触发的熔断器需要冷却多久才能恢复",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert called == [
        "E-9001 归属服务",
        "BillingCore 触发的熔断器",
        "Breaker-B7 恢复冷却时长",
    ]
    assert outcome.followup_rounds == 2
    assert outcome.model_calls == 5
    assert outcome.gaps == ()
    assert outcome.evidence_state == "complete"
    assert outcome.stop_reason is StopReason.EVIDENCE_COMPLETE
    assert outcome.answer is not None and "120 秒" in outcome.answer
    # Rejudge 1 的提示词必须透出 A1 的桥接事实，Rejudge 2 的提示词必须透出 A2 的桥接事实
    assert "E-9001 归属 BillingCore" in llm.prompts[2]
    assert "触发 Breaker-B7" in llm.prompts[3]
    # 轮次记录覆盖 round 1 / 2 / 3
    assert [q.round for q in outcome.queries] == [1, 2, 3]


@pytest.mark.asyncio
async def test_followup_rejudges_all_none_points_for_cross_point_rescue() -> None:
    """补证捞回新材料后重评全部未支撑要点：A3 的补证材料同时回答了 A2 时，A2 也能被救回。"""

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        if sub_query == "q1":
            return [_row("a", content="A1 事实")]
        if sub_query == "补证3":
            return [_row("c", content="同时包含 A2 与 A3 的完整事实")]
        return []

    llm = _ScriptedLLM(
        {
            "points": ["要点1", "要点2", "要点3"],
            "queries": [
                {"point": 1, "query": "q1"},
                {"point": 2, "query": "q2"},
                {"point": 3, "query": "q3"},
            ],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "none", "materials": []},
                {"point": 3, "status": "none", "materials": []},
            ],
            "queries": [
                {"point": 2, "query": "补证2"},
                {"point": 3, "query": "补证3"},
            ],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "supported", "materials": [2]},
                {"point": 3, "status": "supported", "materials": [2]},
            ],
            "queries": [],
        },
        {
            "blocks": [
                {"text": "三个要点均已查实。", "kind": "supported", "primary": [1, 2]},
            ]
        },
    )

    outcome = await research.run_research(
        query="跨要点桥接补证测试",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert {v.point_id: v.status for v in outcome.coverage} == {
        "A1": "supported",
        "A2": "supported",
        "A3": "supported",
    }
    assert outcome.gaps == ()
    assert outcome.answer is not None


@pytest.mark.asyncio
async def test_priority_material_renderer_never_clips_latest_followup_materials() -> None:
    """首轮材料超过 22,000 字时，补证新材料优先进入控制器视野并保持真实 1-based 池序号。"""

    assert research.MAX_DECIDER_MATERIAL_CHARS == 22000

    # 首轮 8 条各 4,000 字 = 32,000 字（远超 22,000 字预算）
    big_rows = [
        _row(f"big{i}", content=f"大材料{i}-" + ("甲" * 3990), rerank_score=0.9 - i * 0.01)
        for i in range(1, 9)
    ]
    new_followup_row = _row(
        "fresh9", content="补证新材料关键结论：冷却窗口 45 秒。", rerank_score=0.99
    )

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        if sub_query == "首轮大查":
            return big_rows
        if sub_query == "补证查冷却":
            return [new_followup_row]
        return []

    llm = _ScriptedLLM(
        {
            "points": ["规则1", "冷却窗口"],
            "queries": [{"point": 1, "query": "首轮大查"}],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "none", "materials": []},
            ],
            "queries": [{"point": 2, "query": "补证查冷却"}],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [1]},
                {"point": 2, "status": "supported", "materials": [9]},
            ],
            "queries": [],
        },
        {
            "blocks": [
                {"text": "规则1与冷却窗口 45 秒均已查明。", "kind": "supported", "primary": [1, 2]}
            ]
        },
    )

    outcome = await research.run_research(
        query="长池下补证防尾截断测试",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    rejudge_prompt = llm.prompts[2]
    # 第 9 条补证新材料必须完整出现在复判提示词中，且保留其真实池序号 "9." 并排在最前
    assert "9. 《技术手册》" in rejudge_prompt
    assert "补证新材料关键结论：冷却窗口 45 秒。" in rejudge_prompt
    assert rejudge_prompt.index("9. 《技术手册》") < rejudge_prompt.index("1. 《技术手册》")
    # 交付前支撑优先重排把第 9 条(0.99)和第 1 条(0.89)按同层置信分提至 Tier 1 (E1, E2)
    assert outcome.materials[0]["chunk_id"] == "chunk-fresh9"
    assert outcome.materials[1]["chunk_id"] == "chunk-big1"
    assert outcome.coverage[0].evidence_ids == ("E2",)
    assert outcome.coverage[1].evidence_ids == ("E1",)
    assert outcome.citations[0]["evidence_ids"] == ["E1", "E2"]


@pytest.mark.asyncio
async def test_support_priority_compaction_reorders_tier1_before_finalizer_and_remaps_ids() -> None:
    """Finalizer 之前按 Tier 1（跨要点轮转 + 同层重排分降序）→ Tier 2 重排材料并同步重映射 E1..En。"""

    # 池中原始顺序：m1(噪声), m2(A2支撑), m3(噪声), m4(A1支撑低分), m5(A1支撑高分)
    rows = [
        _row("m1", content="噪声1", rerank_score=0.95),
        _row("m2", content="A2核心证据", rerank_score=0.80),
        _row("m3", content="噪声3", rerank_score=0.70),
        _row("m4", content="A1核心证据次高", rerank_score=0.60),
        _row("m5", content="A1核心证据最高", rerank_score=0.92),
    ]

    async def _search(_sub_query: str) -> list[dict[str, Any]]:
        return rows

    llm = _ScriptedLLM(
        {
            "points": ["要点A1", "要点A2"],
            "queries": [{"point": 1, "query": "查全部"}],
        },
        {
            "points": [
                {"point": 1, "status": "supported", "materials": [4, 5]},
                {"point": 2, "status": "supported", "materials": [2]},
            ],
            "queries": [],
        },
        # Compaction 跨要点轮转后：第 1 层 E1=m5(A1, 0.92), E2=m2(A2, 0.80)；第 2 层 E3=m4(A1, 0.60)；Tier 2: E4=m1, E5=m3
        {
            "blocks": [
                {"text": "A1 由 E1/E3 支撑。", "kind": "supported", "primary": [1, 3]},
                {"text": "A2 由 E2 支撑。", "kind": "supported", "primary": [2]},
            ]
        },
    )

    outcome = await research.run_research(
        query="测试支撑优先材料重排",
        tenant_id=TENANT,
        search=_search,
        llm_factory=_factory(llm),
        limits=DEFAULT_RESEARCH_LIMITS,
    )

    assert [m["chunk_id"] for m in outcome.materials] == [
        "chunk-m5",
        "chunk-m2",
        "chunk-m4",
        "chunk-m1",
        "chunk-m3",
    ]
    assert [(v.point_id, v.evidence_ids) for v in outcome.coverage] == [
        ("A1", ("E1", "E3")),
        ("A2", ("E2",)),
    ]
    assert [c["evidence_ids"] for c in outcome.citations] == [["E1", "E3"], ["E2"]]
    # Finalizer 提示词看到的序号 1/2/3 就是重排后的 m5/m2/m4
    finalizer_prompt = llm.prompts[2]
    assert "1. 《技术手册》 · 目录 > m5" in finalizer_prompt
    assert "2. 《技术手册》 · 目录 > m2" in finalizer_prompt
    assert "3. 《技术手册》 · 目录 > m4" in finalizer_prompt


def test_support_compaction_round_robin_keeps_all_four_points_inside_top_five() -> None:
    """即使 A1 挂载 3 条支撑材料，跨要点轮转仍保证 A1..A4 的核心证据全部进入 Top-4（不挤出 Top-5）。"""

    from app.services.research.evidence import compact_materials_by_support

    materials = [
        _row("a1_1", content="A1-1", rerank_score=0.90),
        _row("a1_2", content="A1-2", rerank_score=0.88),
        _row("a1_3", content="A1-3", rerank_score=0.85),
        _row("a2_1", content="A2-1", rerank_score=0.95),
        _row("a3_1", content="A3-1", rerank_score=0.82),
        _row("a4_1", content="A4-1", rerank_score=0.91),
        _row("noise", content="噪声", rerank_score=0.99),
    ]
    coverage = [
        research.PointVerdict("A1", research.SUPPORT_SUPPORTED, ("E1", "E2", "E3")),
        research.PointVerdict("A2", research.SUPPORT_SUPPORTED, ("E4",)),
        research.PointVerdict("A3", research.SUPPORT_SUPPORTED, ("E5",)),
        research.PointVerdict("A4", research.SUPPORT_SUPPORTED, ("E6",)),
    ]

    reordered, _rounds, remapped, tier1_count = compact_materials_by_support(
        materials=materials,
        material_rounds=[1] * len(materials),
        coverage=coverage,
    )

    assert tier1_count == 6
    # 第 1 层按置信分降序覆盖全部 4 个要点：a2_1(0.95), a4_1(0.91), a1_1(0.90), a3_1(0.82)
    assert [m["chunk_id"] for m in reordered[:4]] == [
        "chunk-a2_1",
        "chunk-a4_1",
        "chunk-a1_1",
        "chunk-a3_1",
    ]
    assert reordered[6]["chunk_id"] == "chunk-noise"
    remapped_by_pid = {v.point_id: v.evidence_ids for v in remapped}
    assert remapped_by_pid["A2"] == ("E1",)
    assert remapped_by_pid["A4"] == ("E2",)
    assert remapped_by_pid["A1"] == ("E3", "E5", "E6")
    assert remapped_by_pid["A3"] == ("E4",)
