"""受控 Research 的全局硬上限、不可变预算对象与六种停止原因（票 #148 / #267）。

六项预算参数自 #267 起可在密钥配置（``KeyPolicy``）上按外部应用独立调节，但每一项
都受限于本模块写死在代码里的全局合法区间 ``[MIN, MAX]``（不走环境变量，任何租户或
密钥配置都无法把受控 Research 调成无界自由循环或失控账单）：

| 预算项 | 最小值 | 默认值 | 全局硬上限 | 说明 |
| --- | --- | --- | --- | --- |
| ``max_points`` | 1 | 5 | 6 | 一次 Research 最多拆出的要点个数 |
| ``max_first_round_queries`` | 1 | 4 | 5 | 首轮并行子检索条数上限 |
| ``max_followup_rounds`` | 0 | 2 | 3 | 最多补证轮数（0 = 关闭补证） |
| ``max_followup_queries`` | 1 | 2 | 4 | 每轮定向补证子检索条数上限 |
| ``max_model_calls`` | 2 | 5 | 7 | 整次调用的模型调用次数上限（且 ≥ ``max_followup_rounds + 2``） |
| ``stage_budget_seconds`` | 15 | 90 | 180 | 整次调用的阶段间时间预算（秒） |

**阶段预算是「阶段间检查」，不是硬超时**：它在进入新阶段之前判一次，绝不强制中断
已经发出的单次外部请求（一次子检索、一次模型调用）。生成阶段单次调用的硬超时
（:data:`FINALIZER_TIMEOUT_SECONDS`）是唯一例外。

兼容说明：模块级常量 :data:`MAX_POINTS` / :data:`MAX_FIRST_ROUND_QUERIES` /
:data:`MAX_FOLLOWUP_QUERIES` / :data:`MAX_FOLLOWUP_ROUNDS` / :data:`MAX_MODEL_CALLS` /
:data:`STAGE_BUDGET_SECONDS` 继续保留供既有 v1 状态机与历史评测脚本兼容读取；
运行时受控 Research 消费不可变值对象 :class:`ResearchLimits`。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Final

#: 响应里的计划名（父 spec：「元数据含计划名 ``research_fixed``」）。
PLAN_NAME: Final[str] = "research_fixed"

# ───────────────────────────────────────────── 密钥配置级全局硬上下界与默认值（#267）

RESEARCH_MAX_POINTS_MIN: Final[int] = 1
RESEARCH_MAX_POINTS_DEFAULT: Final[int] = 5
RESEARCH_MAX_POINTS_MAX: Final[int] = 6

RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN: Final[int] = 1
RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT: Final[int] = 4
RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX: Final[int] = 5

RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN: Final[int] = 0
RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT: Final[int] = 2
RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX: Final[int] = 3

RESEARCH_MAX_FOLLOWUP_QUERIES_MIN: Final[int] = 1
RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT: Final[int] = 2
RESEARCH_MAX_FOLLOWUP_QUERIES_MAX: Final[int] = 4

RESEARCH_MAX_MODEL_CALLS_MIN: Final[int] = 2
RESEARCH_MAX_MODEL_CALLS_DEFAULT: Final[int] = 5
RESEARCH_MAX_MODEL_CALLS_MAX: Final[int] = 7

RESEARCH_STAGE_BUDGET_SECONDS_MIN: Final[int] = 15
RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT: Final[int] = 90
RESEARCH_STAGE_BUDGET_SECONDS_MAX: Final[int] = 180

#: 密钥配置列名 → ``(min, max, default)``，配置校验与控制台入参校验共用这一份真相。
RESEARCH_LIMIT_BOUNDS: Final[dict[str, tuple[int, int, int]]] = {
    "research_max_points": (
        RESEARCH_MAX_POINTS_MIN,
        RESEARCH_MAX_POINTS_MAX,
        RESEARCH_MAX_POINTS_DEFAULT,
    ),
    "research_max_first_round_queries": (
        RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN,
        RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX,
        RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT,
    ),
    "research_max_followup_rounds": (
        RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN,
        RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX,
        RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT,
    ),
    "research_max_followup_queries": (
        RESEARCH_MAX_FOLLOWUP_QUERIES_MIN,
        RESEARCH_MAX_FOLLOWUP_QUERIES_MAX,
        RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT,
    ),
    "research_max_model_calls": (
        RESEARCH_MAX_MODEL_CALLS_MIN,
        RESEARCH_MAX_MODEL_CALLS_MAX,
        RESEARCH_MAX_MODEL_CALLS_DEFAULT,
    ),
    "research_stage_budget_seconds": (
        RESEARCH_STAGE_BUDGET_SECONDS_MIN,
        RESEARCH_STAGE_BUDGET_SECONDS_MAX,
        RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT,
    ),
}

# ───────────────────────────────────────────── 向后兼容的既有 v1 模块级常量

#: 一次 Research 最多拆出几个要点。
MAX_POINTS: Final[int] = 5

#: 首轮并行子检索的条数上限（v1 兼容常量）。
MAX_FIRST_ROUND_QUERIES: Final[int] = 3

#: 补证轮的子检索条数上限（v1 兼容常量）。
MAX_FOLLOWUP_QUERIES: Final[int] = 2

#: 补证最多跑几轮（v1 兼容常量）。
MAX_FOLLOWUP_ROUNDS: Final[int] = 1

#: 整次调用的模型调用次数上限（v1 兼容常量）。
MAX_MODEL_CALLS: Final[int] = 4

#: 生成阶段**单次调用**的硬超时（秒）。它是状态机里唯一的硬超时。
FINALIZER_TIMEOUT_SECONDS: Final[float] = 30.0

#: 整次调用的阶段预算（秒）。**阶段间检查**，不中断已发出的单次请求。
STAGE_BUDGET_SECONDS: Final[int] = 90


@dataclass(frozen=True)
class ResearchLimits:
    """一次受控 Research 运行时实际生效的不可变预算对象（#267）。"""

    max_points: int = RESEARCH_MAX_POINTS_DEFAULT
    max_first_round_queries: int = RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT
    max_followup_rounds: int = RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT
    max_followup_queries: int = RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT
    max_model_calls: int = RESEARCH_MAX_MODEL_CALLS_DEFAULT
    stage_budget_seconds: int = RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT

    @property
    def max_total_searches(self) -> int:
        """本次预算下允许执行的子检索自然上限（首轮 + 补证轮 × 每轮条数）。"""

        return self.max_first_round_queries + self.max_followup_rounds * self.max_followup_queries

    def as_dict(self) -> dict[str, int]:
        """序列化为响应 ``metadata.tenant_policy.research_limits`` 的字典形状。"""

        return {
            "max_points": self.max_points,
            "max_first_round_queries": self.max_first_round_queries,
            "max_followup_rounds": self.max_followup_rounds,
            "max_followup_queries": self.max_followup_queries,
            "max_model_calls": self.max_model_calls,
            "stage_budget_seconds": self.stage_budget_seconds,
        }


#: 默认受控 Research 预算对象（与迁移 ``server_default`` 及控制台新建默认值同源）。
DEFAULT_RESEARCH_LIMITS: Final[ResearchLimits] = ResearchLimits()


_LIMIT_FIELD_BOUNDS: Final[tuple[tuple[str, str, int, int], ...]] = (
    (
        "max_points",
        "research_max_points",
        RESEARCH_MAX_POINTS_MIN,
        RESEARCH_MAX_POINTS_MAX,
    ),
    (
        "max_first_round_queries",
        "research_max_first_round_queries",
        RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN,
        RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX,
    ),
    (
        "max_followup_rounds",
        "research_max_followup_rounds",
        RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN,
        RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX,
    ),
    (
        "max_followup_queries",
        "research_max_followup_queries",
        RESEARCH_MAX_FOLLOWUP_QUERIES_MIN,
        RESEARCH_MAX_FOLLOWUP_QUERIES_MAX,
    ),
    (
        "max_model_calls",
        "research_max_model_calls",
        RESEARCH_MAX_MODEL_CALLS_MIN,
        RESEARCH_MAX_MODEL_CALLS_MAX,
    ),
    (
        "stage_budget_seconds",
        "research_stage_budget_seconds",
        RESEARCH_STAGE_BUDGET_SECONDS_MIN,
        RESEARCH_STAGE_BUDGET_SECONDS_MAX,
    ),
)


def _check_int_in_range(value: Any, *, field_name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{field_name} 必须是 {low}~{high} 的整数，收到：{value!r}")
    return value


def validate_research_limits(
    limits: ResearchLimits | None = None,
    *,
    max_points: Any = None,
    max_first_round_queries: Any = None,
    max_followup_rounds: Any = None,
    max_followup_queries: Any = None,
    max_model_calls: Any = None,
    stage_budget_seconds: Any = None,
) -> ResearchLimits:
    """校验一组受控 Research 预算参数是否处于全局硬上下界内且彼此自洽。

    规则：
    1. 六项参数均为严格整数（拒绝 ``bool`` / ``float`` / ``str``）且落在各自 ``[MIN, MAX]`` 闭区间；
    2. 模型调用上限至少满足 ``max_model_calls >= max_followup_rounds + 2``（0 轮补证最低 2 次，
       满足快路径规划+合成；每增加 1 轮补证至少多需 1 次覆盖判定/复判调用）。
    """

    base = limits if limits is not None else DEFAULT_RESEARCH_LIMITS
    raw_values = {
        "max_points": base.max_points if max_points is None else max_points,
        "max_first_round_queries": (
            base.max_first_round_queries
            if max_first_round_queries is None
            else max_first_round_queries
        ),
        "max_followup_rounds": (
            base.max_followup_rounds if max_followup_rounds is None else max_followup_rounds
        ),
        "max_followup_queries": (
            base.max_followup_queries if max_followup_queries is None else max_followup_queries
        ),
        "max_model_calls": base.max_model_calls if max_model_calls is None else max_model_calls,
        "stage_budget_seconds": (
            base.stage_budget_seconds if stage_budget_seconds is None else stage_budget_seconds
        ),
    }

    checked: dict[str, int] = {}
    for attr, policy_field, low, high in _LIMIT_FIELD_BOUNDS:
        checked[attr] = _check_int_in_range(
            raw_values[attr],
            field_name=policy_field,
            low=low,
            high=high,
        )

    min_required_calls = checked["max_followup_rounds"] + 2
    if checked["max_model_calls"] < min_required_calls:
        raise ValueError(
            "research_max_model_calls "
            f"({checked['max_model_calls']}) 不能低于当前补证轮数 "
            f"({checked['max_followup_rounds']}) 所需的最低模型调用次数（{min_required_calls}）"
        )

    return ResearchLimits(**checked)


class StopReason(str, Enum):
    """六种固定停止原因：``str`` 混入是为了让它能直接进响应 JSON，不必再翻译一次。"""

    EVIDENCE_COMPLETE = "evidence_complete"
    NO_NEW_EVIDENCE = "no_new_evidence"
    MAX_ROUNDS = "max_rounds"
    DUPLICATE_QUERY = "duplicate_query"
    TIMEOUT = "timeout"
    BUDGET_EXHAUSTED = "budget_exhausted"


__all__ = [
    "DEFAULT_RESEARCH_LIMITS",
    "FINALIZER_TIMEOUT_SECONDS",
    "MAX_FIRST_ROUND_QUERIES",
    "MAX_FOLLOWUP_QUERIES",
    "MAX_FOLLOWUP_ROUNDS",
    "MAX_MODEL_CALLS",
    "MAX_POINTS",
    "PLAN_NAME",
    "RESEARCH_LIMIT_BOUNDS",
    "RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT",
    "RESEARCH_MAX_FIRST_ROUND_QUERIES_MAX",
    "RESEARCH_MAX_FIRST_ROUND_QUERIES_MIN",
    "RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT",
    "RESEARCH_MAX_FOLLOWUP_QUERIES_MAX",
    "RESEARCH_MAX_FOLLOWUP_QUERIES_MIN",
    "RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT",
    "RESEARCH_MAX_FOLLOWUP_ROUNDS_MAX",
    "RESEARCH_MAX_FOLLOWUP_ROUNDS_MIN",
    "RESEARCH_MAX_MODEL_CALLS_DEFAULT",
    "RESEARCH_MAX_MODEL_CALLS_MAX",
    "RESEARCH_MAX_MODEL_CALLS_MIN",
    "RESEARCH_MAX_POINTS_DEFAULT",
    "RESEARCH_MAX_POINTS_MAX",
    "RESEARCH_MAX_POINTS_MIN",
    "RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT",
    "RESEARCH_STAGE_BUDGET_SECONDS_MAX",
    "RESEARCH_STAGE_BUDGET_SECONDS_MIN",
    "ResearchLimits",
    "STAGE_BUDGET_SECONDS",
    "StopReason",
    "validate_research_limits",
]
