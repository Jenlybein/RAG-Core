"""受控 Research v2：LangGraph 有界证据图谱编排包（ADR-0029 / ADR-0039）。

```text
START → plan ─┬─ route=direct & 单要点 ──→ direct_search ──→ synthesize → END
              └─ parallel / multihop ────→ initial_search → judge ─┬─ 需补证 ──→ followup → recheck ─┐
                                                                    │              ▲                  │
                                                                    │              └── 仍需继续补证 ───┘
                                                                    └─ 齐备 / 达上限 / 无新证 ────────→ synthesize → END
```

模块分层：
* :mod:`app.services.research.state` — 纯数据 :class:`ResearchState`、领域模型与只读 :class:`ResearchRuntime`；
* :mod:`app.services.research.prompts` — 规划/判定系统与用户提示词、22,000 字优先级配额材料渲染器；
* :mod:`app.services.research.evidence` — 输出收敛校验、DAG 破环、轮转共识融合与 Tier 1/2 支撑重排；
* :mod:`app.services.research.nodes` — 7 个语义图节点函数与 5 条显式条件边路由；
* :mod:`app.services.research.graph` — 无状态内存 ``StateGraph`` 编译、Mermaid 导出与公开入口。

**定义闸（ADR-0029）**：「支撑」= 材料里能**直接读出**该事实，不是「主题相关」。要点由只看得见
问题的规划阶段产出（基准在问题侧，不在材料侧）；``none`` 是一等输出并进入 ``coverage.gaps``，
``unknown`` 表示尚未核验（绝不冒充缺口或支撑）。

本 ``__init__`` 重导出全部既有公开符号与历史评测脚本兼容符号，确保所有调用方零改动迁移。
"""

from __future__ import annotations

from app.services.research.evidence import _coerce_coverage, _coerce_plan, material_key
from app.services.research.graph import (
    build_research_graph,
    compute_recursion_limit,
    finalize_controlled_pool,
    judge_controlled_pool,
    render_research_graph_mermaid,
    run_research,
)
from app.services.research.nodes import _Run
from app.services.research.prompts import (
    _JUDGE_SYSTEM,
    _PLANNER_SYSTEM,
    build_judge_prompt,
    build_planner_prompt,
)
from app.services.research.state import (
    MAX_DECIDER_ITEM_CHARS,
    MAX_DECIDER_MATERIAL_CHARS,
    ROUTE_DIRECT,
    ROUTE_MULTIHOP,
    ROUTE_PARALLEL,
    SUPPORT_NONE,
    SUPPORT_SUPPORTED,
    SUPPORT_UNKNOWN,
    Clock,
    ControlledFinalizeResult,
    ControlledJudgeResult,
    CoverageJudgement,
    FollowupReason,
    LLMFactory,
    PlanPoint,
    PlanPointIn,
    PlanQuery,
    PlannedQuery,
    PointSupportOut,
    PointVerdict,
    ResearchOutcome,
    ResearchPlan,
    ResearchRoute,
    ResearchRuntime,
    ResearchState,
    SearchCallable,
    _gap_point_ids,
)
from app.services.research_limits import (
    MAX_FIRST_ROUND_QUERIES,
    MAX_FOLLOWUP_QUERIES,
    MAX_FOLLOWUP_ROUNDS,
    MAX_MODEL_CALLS,
    MAX_POINTS,
    STAGE_BUDGET_SECONDS,
)

__all__ = [
    "Clock",
    "ControlledFinalizeResult",
    "ControlledJudgeResult",
    "CoverageJudgement",
    "FollowupReason",
    "LLMFactory",
    "MAX_DECIDER_ITEM_CHARS",
    "MAX_DECIDER_MATERIAL_CHARS",
    "MAX_FIRST_ROUND_QUERIES",
    "MAX_FOLLOWUP_QUERIES",
    "MAX_FOLLOWUP_ROUNDS",
    "MAX_MODEL_CALLS",
    "MAX_POINTS",
    "PlanPoint",
    "PlanPointIn",
    "PlanQuery",
    "PlannedQuery",
    "PointSupportOut",
    "PointVerdict",
    "ROUTE_DIRECT",
    "ROUTE_MULTIHOP",
    "ROUTE_PARALLEL",
    "ResearchOutcome",
    "ResearchPlan",
    "ResearchRoute",
    "ResearchRuntime",
    "ResearchState",
    "STAGE_BUDGET_SECONDS",
    "SUPPORT_NONE",
    "SUPPORT_SUPPORTED",
    "SUPPORT_UNKNOWN",
    "SearchCallable",
    "build_judge_prompt",
    "build_planner_prompt",
    "build_research_graph",
    "compute_recursion_limit",
    "finalize_controlled_pool",
    "judge_controlled_pool",
    "material_key",
    "render_research_graph_mermaid",
    "run_research",
    # 历史评测脚本兼容符号（eval_t165 / eval_t167 / eval_t168）
    "_JUDGE_SYSTEM",
    "_PLANNER_SYSTEM",
    "_Run",
    "_coerce_coverage",
    "_coerce_plan",
    "_gap_point_ids",
]
