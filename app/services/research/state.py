"""受控 Research 状态定义、领域数据模型与只读运行时依赖（ADR-0029 / ADR-0039）。

本模块严格隔离两类数据：
1. **纯数据图状态**（:class:`ResearchState`）：只承载可序列化的业务数据与计数，绝不混入
   回调、模型客户端、时钟函数或数据库会话；
2. **只读运行时依赖**（:class:`ResearchRuntime`）：经 LangGraph ``RunnableConfig`` 的
   ``configurable["runtime"]`` 传入各节点，提供检索内核、模型工厂、单调时钟与六项硬预算上限。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Literal, TypedDict

from pydantic import BaseModel, Field, field_validator

from app.services.citation_blocks import COMPLETENESS_MISSING
from app.services.query_intent import INTENT_NO_CONTENT, INTENT_SEARCH, QueryIntent
from app.services.research_limits import ResearchLimits, StopReason

#: 注入的检索内核：**一次子查询一次调用**，返回交付单元（折叠之后的一条 = 一节）。
#: 它自己不写归属索引、不记账、不发观测——那是外层每次调用各一次的活（ADR-0028）。
SearchCallable = Callable[[str], Awaitable[Sequence[Mapping[str, Any]]]]
DirectSearchCallable = Callable[[str, str | None], Awaitable[Sequence[Mapping[str, Any]]]]

#: 模型工厂（协程）：与已撤销的编排块那套 ``llm_factory`` 同形（ADR-0029 / ADR-0032）。
LLMFactory = Callable[[], Awaitable[Any]]

#: 单调时钟的注入缝：阶段预算要能被用例推到 90 秒之外，而不必真的等 90 秒。
Clock = Callable[[], float]

#: 判断阶段的提示词预算（字符）：材料再长也不能把一次判断变成一次读整库。
#: 它**不是**六条硬上限之一（那六条是成本契约），只是提示词长度的上限（#269 提升至 22,000）。
MAX_DECIDER_MATERIAL_CHARS = 22000
MAX_DECIDER_ITEM_CHARS = 2000

#: 逐要点覆盖判定的三个词（**一处定义**，响应里的 ``coverage.points[].status`` 取它们）：
#:
#: * :data:`SUPPORT_SUPPORTED`：材料里能**直接读出**该要点的事实（判定给材料序号）；
#: * :data:`SUPPORT_NONE`：材料里没有能直接读出它的事实——**缺口**，会进 ``coverage.gaps``；
#: * :data:`SUPPORT_UNKNOWN`：**不知道**（判定没跑、判定失败，或补证捞到新材料但没有再审
#:   一次）。它与 ``none`` 是两件事：``none`` 是「知道没有」，``unknown`` 是「不敢说没有」。
SUPPORT_SUPPORTED: Final[str] = "supported"
SUPPORT_NONE: Final[str] = "none"
SUPPORT_UNKNOWN: Final[str] = "unknown"

#: 规划路由：``direct`` 单事实快路径（2 次 LLM 调用）、``parallel`` 多要点并行、``multihop`` 依赖多跳。
ResearchRoute = Literal["direct", "parallel", "multihop"]
ROUTE_DIRECT: Final[ResearchRoute] = "direct"
ROUTE_PARALLEL: Final[ResearchRoute] = "parallel"
ROUTE_MULTIHOP: Final[ResearchRoute] = "multihop"

FollowupReason = Literal["bridge_hop", "rephrase", "absent_likely"]


# ─────────────────────────────────────────────────────────── 结构化输出（模型只给两种文本）


class PlanPointIn(BaseModel):
    """规划器输出的单个要点：一句话 + 可选前置依赖（1-based 序号或 ``A1`` 形式）。"""

    text: str
    depends_on: list[int | str] = Field(default_factory=list)


class PlannedQuery(BaseModel):
    """一条查询 + 它绑定的要点序号（1-based，指向本次要点清单）+ 可选补证原因。

    「绑定」是**结构性**的：模型只能点已经由它自己列出的要点序号，点不到别处去。于是
    「这条查询是为了补哪一块」不需要模型再用自然语言交代——那正是最容易被注入的内容。
    """

    point: int
    query: str
    reason: FollowupReason | None = None

    @field_validator("reason", mode="before")
    @classmethod
    def _unknown_reason_is_none(cls, value: Any) -> str | None:
        if isinstance(value, str):
            cleaned = value.strip().lower()
            if cleaned in ("bridge_hop", "rephrase", "absent_likely"):
                return cleaned
        return None


class ResearchPlan(BaseModel):
    """规划阶段的结构化输出：意图判定 + 路由 + 依赖要点 DAG + 首轮查询。**没有答案，没有正文。**

    ``intent`` 与 ``/rewrite`` 共用一套词表（``app.services.query_intent``）：判成 ``no_content``
    时端点在任何子检索之前停下。``route`` 缺省或不可识别时回落 ``parallel``，保证既有调用与
    测试替身 100% 向后兼容；``points`` 同时接受旧版 ``list[str]`` 与新版 ``list[PlanPointIn]``。
    """

    points: list[str | PlanPointIn] = Field(default_factory=list)
    queries: list[PlannedQuery] = Field(default_factory=list)
    intent: QueryIntent = INTENT_SEARCH
    route: ResearchRoute = ROUTE_PARALLEL
    rewritten_query: str | None = None
    reason: str | None = None

    @field_validator("intent", mode="before")
    @classmethod
    def _unknown_intent_means_search(cls, value: Any) -> QueryIntent:
        return INTENT_NO_CONTENT if value == INTENT_NO_CONTENT else INTENT_SEARCH  # type: ignore[return-value]

    @field_validator("route", mode="before")
    @classmethod
    def _unknown_route_means_parallel(cls, value: Any) -> ResearchRoute:
        if isinstance(value, str):
            cleaned = value.strip().lower()
            if cleaned in (ROUTE_DIRECT, ROUTE_PARALLEL, ROUTE_MULTIHOP):
                return cleaned  # type: ignore[return-value]
        return ROUTE_PARALLEL  # type: ignore[return-value]


class PointSupportOut(BaseModel):
    """一个要点的覆盖判定，**模型能表达的全部**：要点序号 + 状态 + 支撑它的材料序号 + 桥接事实。

    状态只有两个（``supported`` / ``none``）：要模型「有就说有、没有就说没有」，不许它拿
    一个「部分支持」逃出去。``extracted_fact`` 仅在 ``supported`` 时用于提炼可供下游多跳要点
    使用的关键桥接实体、错误码、版本或阈值。
    """

    point: int
    status: Literal["supported", "none"]
    materials: list[int] = Field(default_factory=list)
    extracted_fact: str | None = None


class CoverageJudgement(BaseModel):
    """③ 覆盖判定的结构化输出：逐要点结论 + 只针对 ``none`` 的补证查询。"""

    points: list[PointSupportOut] = Field(default_factory=list)
    queries: list[PlannedQuery] = Field(default_factory=list)


# ─────────────────────────────────────────────────────────── 交回的形状


@dataclass(frozen=True)
class PlanPoint:
    """计划里的一个要点：``A1`` 起编号 + 模型给的一句话（不是正文）+ 规范化前置依赖。"""

    point_id: str
    text: str
    depends_on: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanQuery:
    """计划里的一条查询：绑定要点 + 轮次（1 首轮 / 2.. 补证）。

    ``round`` 是「它属于哪一轮」的唯一表达：响应只给轮次计数与每条查询的轮次，**不给**
    每一轮内部的分组结构——那是内部候选池的形状（父 spec：「不返回内部候选池全文」）。
    """

    point_id: str
    query: str
    round: int


@dataclass(frozen=True)
class PointVerdict:
    """一个要点的覆盖判定（**已收敛、已校验**）：要点编号 + 状态 + 证据编号 + 可选桥接事实。

    ``status`` 取 :data:`SUPPORT_SUPPORTED` / :data:`SUPPORT_NONE` / :data:`SUPPORT_UNKNOWN`。
    ``evidence_ids``（``E1`` 起）与引用块用的是同一套编号、同一个材料池；``extracted_fact``
    仅作为内部多跳桥接上下文，不改变对外 ``coverage`` 响应契约。
    """

    point_id: str
    status: str
    evidence_ids: tuple[str, ...] = ()
    extracted_fact: str | None = None


def _gap_point_ids(coverage: Sequence[PointVerdict]) -> tuple[str, ...]:
    """缺口 = 判定为 ``none`` 的那些要点编号。**唯一一处推导**（响应与状态机都读它）。

    ``unknown`` 不进缺口：不知道的时候既不该声明「材料不足」，也不该假装有支撑。
    """

    return tuple(item.point_id for item in coverage if item.status == SUPPORT_NONE)


@dataclass(frozen=True)
class ResearchOutcome:
    """一次 Research 交回的东西：计划、材料、轮次计数、元数据、**一个**停止原因与最终回答。"""

    points: tuple[PlanPoint, ...]
    queries: tuple[PlanQuery, ...]
    materials: tuple[dict[str, Any], ...]
    searches: int
    followup_rounds: int
    model_calls: int
    duration_ms: int
    stop_reason: StopReason
    answer: str | None = None
    citations: tuple[dict[str, Any], ...] = ()
    evidence_state: str = COMPLETENESS_MISSING
    sub_search_degraded: tuple[str, ...] = ()
    answer_rejected_reason: str | None = None
    coverage: tuple[PointVerdict, ...] = ()
    route: str = ROUTE_PARALLEL
    rewritten_query: str | None = None
    plan_reason: str | None = None
    hop_trace: tuple[dict[str, Any], ...] = ()

    @property
    def gaps(self) -> tuple[str, ...]:
        """缺口 = 判定为 ``none`` 的那些要点编号（推导见 :func:`_gap_point_ids`）。"""

        return _gap_point_ids(self.coverage)


@dataclass(frozen=True)
class ControlledJudgeResult:
    """静态受控材料池的单次覆盖判定结果（供 Suite R 等评测复用生产判定契约）。"""

    verdicts: tuple[PointVerdict, ...]
    gaps: tuple[str, ...]
    proposed_queries: tuple[PlanQuery, ...]
    model_calls: int


@dataclass(frozen=True)
class ControlledFinalizeResult:
    """静态受控材料池的单次引用块合成结果（供 Suite R 缺口闸复用生产合成契约）。"""

    answer: str | None
    citations: tuple[dict[str, Any], ...]
    evidence_state: str
    answer_rejected_reason: str | None
    model_calls: int


class _IllegalOutput(Exception):
    """模型输出不合法（结构不对 / 点到不存在的要点 / 查询为空）。只在本包内部流转。"""


def _dedupe(reasons: Sequence[str]) -> tuple[str, ...]:
    """去重保序：同一个原因出现两次不给任何信息，空串丢弃。"""

    seen: dict[str, None] = {}
    for reason in reasons:
        if isinstance(reason, str) and reason.strip():
            seen.setdefault(reason, None)
    return tuple(seen)


# ─────────────────────────────────────────────────────────── LangGraph 纯数据状态与只读运行时


class ResearchState(TypedDict, total=False):
    """受控 Research 的纯数据图状态（ADR-0039）。

    严禁存入任何不可序列化对象（检索回调、LLM Provider、单调时钟、DB Session 等）；
    这些依赖一律通过只读 :class:`ResearchRuntime` 经 ``RunnableConfig`` 注入。
    """

    query: str
    tenant_id: str
    kb_context: str | None
    route: str
    is_direct_fast_path: bool
    rewritten_query: str | None
    plan_reason: str | None
    hop_trace: list[dict[str, Any]]
    points: list[PlanPoint]
    queries: list[PlanQuery]
    materials: list[dict[str, Any]]
    delivered_keys: list[str]
    material_rounds: list[int]
    latest_round: int
    coverage: list[PointVerdict]
    judged: bool
    proposed_queries: list[PlanQuery]
    searches: int
    followup_rounds: int
    model_calls: int
    next_hop_round: int
    stop_reason: StopReason | None
    tier1_count: int
    answer: str | None
    citations: tuple[dict[str, Any], ...]
    evidence_state: str
    answer_rejected_reason: str | None


async def _default_llm_factory() -> Any:
    """惰性 import：Research 关着时不为一项没开的能力付 import 代价。

    第 13 步起只有 ``default`` 一个角色：规划 / 判定 / 复查 / 生成四阶段共用它，
    不再有「快模型 / 强模型」两条装配路径。
    """

    from app.providers.llm import get_llm_provider

    return await get_llm_provider("scene:research")


@dataclass
class ResearchRuntime:
    """单次受控 Research 执行期的只读依赖上下文（随 ``RunnableConfig`` 传入各图节点）。

    规划 / 判定 / 复查共用懒加载缓存的 ``_provider``（与旧状态机 ``_Run._call`` 一致），
    最终引用块合成直接调用 ``await runtime.llm_factory()``（与旧状态机 ``_Run._answer_blocks`` 一致）。
    """

    search: SearchCallable
    llm_factory: LLMFactory
    clock: Clock
    limits: ResearchLimits
    sub_search_degraded: Sequence[str] = ()
    direct_search: DirectSearchCallable | None = None
    started: float = field(init=False)
    _provider: Any = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.started = self.clock()

    async def get_provider(self) -> Any:
        if self._provider is None:
            self._provider = await self.llm_factory()
        return self._provider

    def elapsed(self) -> float:
        return self.clock() - self.started

    def budget_stop(self, model_calls: int) -> StopReason | None:
        """进入新阶段前的唯一闸门：先看时间，再看模型调用次数。

        顺序固定（时间优先）：两个都越界时，报「慢」比报「调用次数多」更贴近调用方的
        感受，而且 ``timeout`` 还能解释「为什么这次明明没到上限次调用也停了」。
        """

        if self.elapsed() >= self.limits.stage_budget_seconds:
            return StopReason.TIMEOUT
        if model_calls >= self.limits.max_model_calls:
            return StopReason.BUDGET_EXHAUSTED
        return None
