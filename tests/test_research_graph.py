"""受控 Research LangGraph 图拓扑、纯数据状态与安全网单测（ADR-0039）。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from app.services import research
from app.services.citation_blocks import AnswerBlockOut, AnswerOut
from app.services.research.state import ResearchRuntime, ResearchState
from app.services.research_limits import ResearchLimits, StopReason

EXPECTED_NODES = {
    "plan",
    "direct_search",
    "initial_search",
    "judge",
    "followup",
    "recheck",
    "synthesize",
}


class _SeqLLM:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    async def chat_structured(self, schema: type[Any], *, system: str, user: str) -> Any:
        self.calls.append(schema.__name__)
        if not self._responses:
            raise AssertionError(f"unexpected LLM call for {schema.__name__}")
        return self._responses.pop(0)


def _row(key: str, text: str) -> dict[str, Any]:
    return {
        "section_id": f"sec-{key}",
        "chunk_id": f"chunk-{key}",
        "title": f"文档-{key}",
        "heading_path": f"章节-{key}",
        "content": text,
        "score": 0.9,
    }


def test_compiled_graph_exposes_expected_semantic_nodes_and_mermaid() -> None:
    """编译图必须包含 7 个语义节点，并支持确定性 Mermaid 导出与单例缓存。"""

    graph_a = research.build_research_graph()
    graph_b = research.build_research_graph()
    assert graph_a is graph_b, "无状态编译图应缓存复用，避免每次请求重复 compile"

    drawable = graph_a.get_graph()
    node_names = set(drawable.nodes.keys()) - {"__start__", "__end__"}
    assert node_names == EXPECTED_NODES

    mermaid = research.render_research_graph_mermaid()
    assert isinstance(mermaid, str) and mermaid.strip()
    for name in EXPECTED_NODES:
        assert name in mermaid, f"Mermaid 图缺少节点 {name}"


def test_research_state_is_pure_data_with_zero_callables() -> None:
    """``ResearchState`` 只承载纯业务状态数据，运行时依赖严格留在 ``ResearchRuntime``。"""

    annotations = ResearchState.__annotations__
    for field_name, annotation in annotations.items():
        text = str(annotation)
        for forbidden in ("Callable", "Awaitable", "ResearchRuntime", "AsyncSession", "Clock"):
            assert forbidden not in text, f"ResearchState.{field_name} 不得包含 {forbidden}: {text}"

    # 真实跑一趟图并核查终态 dict：绝不包含 callable 或 ResearchRuntime 实例。
    llm = _SeqLLM(
        [
            research.ResearchPlan(
                route="direct",
                points=[research.PlanPointIn(text="退款到账时效")],
                queries=[research.PlannedQuery(point=1, query="退款多久到账")],
            ),
            AnswerOut(
                blocks=[
                    AnswerBlockOut(
                        text="退款在 3 个工作日内原路退回。",
                        kind="supported",
                        primary=[1],
                    )
                ]
            ),
        ]
    )

    async def _llm_factory() -> _SeqLLM:
        return llm

    async def _search(_query: str) -> list[dict[str, Any]]:
        return [_row("1", "退款在 3 个工作日内原路退回。")]

    limits = ResearchLimits(
        max_points=4,
        max_first_round_queries=4,
        max_followup_rounds=2,
        max_followup_queries=2,
        max_model_calls=6,
        stage_budget_seconds=90,
    )
    runtime = ResearchRuntime(
        search=_search,
        llm_factory=_llm_factory,
        clock=lambda: 0.0,
        limits=limits,
    )
    initial_state: ResearchState = {
        "query": "退款多久到账",
        "tenant_id": "t-graph",
        "kb_context": None,
        "route": research.ROUTE_PARALLEL,
        "is_direct_fast_path": False,
        "points": [],
        "queries": [],
        "materials": [],
        "delivered_keys": [],
        "material_rounds": [],
        "latest_round": 1,
        "coverage": [],
        "judged": False,
        "proposed_queries": [],
        "searches": 0,
        "followup_rounds": 0,
        "model_calls": 0,
        "next_hop_round": 2,
        "stop_reason": None,
        "tier1_count": 0,
        "answer": None,
        "citations": (),
        "evidence_state": "missing",
        "answer_rejected_reason": None,
    }
    final_state: Mapping[str, Any] = asyncio.run(
        research.build_research_graph().ainvoke(
            initial_state,
            config={
                "configurable": {"runtime": runtime},
                "recursion_limit": research.compute_recursion_limit(limits),
            },
        )
    )
    for key, value in final_state.items():
        assert not callable(value), f"图状态字段 {key} 不应为 callable"
        assert not isinstance(value, ResearchRuntime), f"图状态字段 {key} 不应持有 ResearchRuntime"


def test_recursion_limit_safety_net_never_preempts_adr_0029_max_rounds() -> None:
    """即使拉满 3 轮补证 + 复查循环，也必须由 ADR-0029 预算闸优雅返回 ``max_rounds``，绝不抛 ``GraphRecursionError``。"""

    limits = ResearchLimits(
        max_points=4,
        max_first_round_queries=2,
        max_followup_rounds=3,
        max_followup_queries=1,
        max_model_calls=7,
        stage_budget_seconds=90,
    )
    assert research.compute_recursion_limit(limits) >= 25

    llm = _SeqLLM(
        [
            research.ResearchPlan(
                route="multihop",
                points=[
                    research.PlanPointIn(text="核心错误码"),
                    research.PlanPointIn(text="对应排查步骤", depends_on=[1]),
                ],
                queries=[research.PlannedQuery(point=1, query="核心错误码是什么")],
            ),
            # judge（首轮）：A1 支撑，A2 缺口，提出第 1 轮补证
            research.CoverageJudgement(
                points=[
                    research.PointSupportOut(
                        point=1, status="supported", materials=[1], extracted_fact="ERR_9001"
                    ),
                    research.PointSupportOut(point=2, status="none", materials=[]),
                ],
                queries=[
                    research.PlannedQuery(
                        point=2, query="ERR_9001 排查步骤 hop1", reason="bridge_hop"
                    )
                ],
            ),
            # recheck 1：仍缺口，提出第 2 轮补证
            research.CoverageJudgement(
                points=[
                    research.PointSupportOut(
                        point=1, status="supported", materials=[1], extracted_fact="ERR_9001"
                    ),
                    research.PointSupportOut(point=2, status="none", materials=[]),
                ],
                queries=[
                    research.PlannedQuery(
                        point=2, query="ERR_9001 排查步骤 hop2", reason="bridge_hop"
                    )
                ],
            ),
            # recheck 2：仍缺口，提出第 3 轮补证
            research.CoverageJudgement(
                points=[
                    research.PointSupportOut(
                        point=1, status="supported", materials=[1], extracted_fact="ERR_9001"
                    ),
                    research.PointSupportOut(point=2, status="none", materials=[]),
                ],
                queries=[
                    research.PlannedQuery(
                        point=2, query="ERR_9001 排查步骤 hop3", reason="bridge_hop"
                    )
                ],
            ),
            # recheck 3：到达 max_followup_rounds=3，停止并进入 synthesize
            research.CoverageJudgement(
                points=[
                    research.PointSupportOut(
                        point=1, status="supported", materials=[1], extracted_fact="ERR_9001"
                    ),
                    research.PointSupportOut(point=2, status="none", materials=[]),
                ],
                queries=[],
            ),
            # synthesize：保留支撑句 + 缺口句
            AnswerOut(
                blocks=[
                    AnswerBlockOut(
                        text="核心错误码为 ERR_9001。",
                        kind="supported",
                        primary=[1],
                    ),
                    AnswerBlockOut(
                        text="排查步骤材料不足。",
                        kind="insufficient",
                        primary=[],
                    ),
                ]
            ),
        ]
    )

    counter = {"n": 0}

    async def _search(sub_query: str) -> list[dict[str, Any]]:
        counter["n"] += 1
        return [_row(str(counter["n"]), f"关于 {sub_query} 的独立证据片段 {counter['n']}")]

    async def _llm_factory() -> _SeqLLM:
        return llm

    outcome = asyncio.run(
        research.run_research(
            query="核心错误码和排查步骤是什么",
            tenant_id="t-loop",
            search=_search,
            llm_factory=_llm_factory,
            clock=lambda: 0.0,
            limits=limits,
        )
    )

    assert outcome.stop_reason is StopReason.MAX_ROUNDS
    assert outcome.followup_rounds == 3
    assert outcome.model_calls == 6
    assert outcome.searches == 4
    assert outcome.gaps == ("A2",)
    assert outcome.answer is not None
