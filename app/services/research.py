"""受控 Research v2：有界证据图谱状态机（票 #148 / #149 / #164 / #165 / #267 / #269）。

```text
① 规划（问题 + 可选中性知识库范围，绝不进检索材料）
      │ 输出 route（direct / parallel / multihop）+ 带 depends_on 依赖边的原子要点 DAG + 无依赖根要点查询
      │ intent=no_content → 20033；模型调用失败 → 整单 50003（携带上游账务/鉴权归因）
      ├─ route=direct 且单要点 → 单次检索 → 直通 ⑥ 引用块合成（仅 2 次 LLM 调用，反推 A1 覆盖）
      ▼
② 并行检索（共享 AsyncSession 读锁）→ (section_id, section_part) 去重 + 同轮轮转共识与重排分融合
      ▼
③ 覆盖判定与桥接控制器（优先级配额渲染 22,000 字）
      │ 逐要点判「材料里能不能**直接读出**该事实」→ supported(序号, extracted_fact) / none
      │ 全部 supported → evidence_complete
      ▼
④ 迭代定向补证循环（最多 limits.max_followup_rounds 轮，默认 2 轮支持 2~3 跳）
      │ 已解锁下游依赖要点强制结合上游 extracted_fact 构造 bridge_hop 查询
      │ 捞回新材料 → 全部 none 置 unknown → ⑤ 复查（补证新材料优先级 1 进入控制器视野）
      │ 复查合并对 supported 单调；捞不到新材料 → no_new_evidence；重复查询 → duplicate_query
      ▼
⑥ 支撑优先重排（Tier 1 支撑核心证据 → Tier 2 其余候选，同步重映射 E1..En）→ 引用块合成 + 四条硬校验 + 缺口闸
      │ 硬校验/缺口闸/结构拒绝 → answer = null + 完整材料与 coverage.gaps（绝不误报 50003）
```

**基准在问题侧，不在材料侧**（ADR-0029 决策三，本票的核心）。要点由「只看得见问题的」那次
调用产出，所以**材料里没有的东西不会因为归纳不出来而消失**——它会落在某个要点上成为
``none``，再成为 ``coverage.gaps`` 里的一条。反过来做（要点从材料里归纳）会让「材料里没有
的东西」在输出空间里**根本没有位置**：材料里没有 → 归纳不出来 → 不会进要点 → 不会缺核心片
→ 「齐了」恒为真。``tests/test_research_coverage.py`` 用三条守卫钉住这条边界。

**定义闸：「支撑」= 材料里能直接读出该事实，不是「相关」。** 这条定义同时写在提示词
（:data:`_JUDGE_SYSTEM`）与本模块文档里：不写死，模型会把「主题相关」当成「支撑」，
覆盖判定的结论立刻变乐观，而乐观的结论比没有结论更危险——它会替一份缺口答案盖章。

**``none`` 是一等输出，``unknown`` 是它的诚实邻居**：判定没跑 / 判不了时，``coverage`` 里
每条都是 ``unknown``（不知道），而不是 ``none``（知道没有）；补证刚捞到新材料时，那一批要点
也是 ``unknown``——材料到了，但**还没有人回答过**「它支撑这个要点吗」。

``unknown`` **只活到 ⑤ 复查为止**（#165）：复查会把它送回同一次判定提示词，落成
``supported`` / ``none``；只有复查本身失败时它才留到最后。这一步是必要的，因为
``unknown`` **不进 ``gaps``**，而缺口闸只认 ``gaps``——不复查就等于「材料到了但没人管它」。
``unknown`` 与 ``none`` 混成一个词，会让缺口闸在「其实有材料」的题上把答案判死；反过来把
``none`` 记成 ``unknown``，缺口就永远不会被声明。

**这是状态机，不是自由循环**：六步按固定顺序各走一次，补证跑完就结束。于是「最慢多久、
最多几次模型调用、最多几次检索」全部可以从 :mod:`app.services.research_limits` 的常量
推出来——**包括 ⑥ 那次复查**：它在什么条件下跑、跑一次还是零次，都是代码里的条件，不是模型
决定的（``_stages`` 里 ``sum(added)`` 与「有没有 unknown」两个判据）。

**「不够就再判断一次」曾经是明确否掉的**（自由循环式自我重试），⑤ 复查不是它：复查**只判**
补证捞回材料的那批要点、**只跑一次**、**不产生新查询**，所以延迟与调用次数的上界仍然可数。
区别在这里：自由循环的上界取决于模型想几轮，⑤ 的上界是两个常量。

**它吃「注入的检索内核 + 模型工厂」两个输入**（ADR-0028 §4）：检索内核是
``Callable[[str], Awaitable[...]]``——一次子查询一次调用；模型工厂与已撤销的编排块同形
（第 13 步起只有一个 ``default`` 角色，见 ADR-0032）。于是六条硬上限与**六种**停止原因都能
脱开真实检索与真实模型被断言（``tests/test_research_state_machine.py``）。

**⑤ 的门槛在另一个模块**（票 #149）：块的结构、四条硬校验、渲染串、三态完整度与缺口闸全在
:mod:`app.services.citation_blocks`，本模块只负责「什么时候问、问哪一份材料、哪几个要点是
缺口、拿到不合法的东西怎么退」。第 13 步起**模型调用失败即整单 50003**（客户重试），
不再有「换快模型兜底」与「规划失败退回原问题」这两条静默降级路径；``stop_reason`` 因此
从七条收敛成六条。

**子查询不进改写、不写归属索引、不记账、不发观测**：这四件事一件都不在本模块里，也不在
它调的内核里（ADR-0028 §2 的五件事全在外层，由 HTTP 入口做一次）。判据只有一句——「每条
子查询都要各做一次，还是每次调用只应做一次」。一次 Research 的身份是一行归属索引、一份
trace，子检索在它里面以阶段出现；归属索引那一行因此写在外层（``research_gate``），本模块
只把「子检索自己降级了哪几条原因」原样收上来（``sub_search_degraded``），供外层与响应共用。

**材料只有一个来源：内核交回的交付单元**。模型只写「要点」「查询」「逐要点的判定」与
「块的一句话」四种文本，它返回的任何正文一律丢弃（材料正文逐字来自库，ADR-0026 §4）。

**第 13 步起：任何模型阶段失败都整单 50003**（规划 / 判定 / 复查 / 生成一视同仁），
客户重试即可。硬校验不过（``AnswerRejected``）不是模型失败，仍按既有规矩返回
``answer = null`` + 完整材料。**子检索失败另行上抛**：它意味着这套集成的检索本身
不可用（关键词引擎没配、库不可见、嵌入服务挂了），如实上抛比包成一份「看起来成功、
材料是空的」响应诚实得多。
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

import structlog
from pydantic import BaseModel, Field, field_validator

from app.core.exceptions import AppError, ErrorCode
from app.providers.upstream_errors import extract_upstream_error, upstream_error_data
from app.services.query_intent import (
    INTENT_NO_CONTENT,
    INTENT_SEARCH,
    QueryIntent,
    ensure_search_intent,
)
from app.services.citation_blocks import (
    COMPLETENESS_MISSING,
    FINALIZER_SYSTEM,
    STATUS_SUPPORTED,
    AnswerOut,
    AnswerRejected,
    FinalAnswer,
    build_finalizer_prompt,
    evidence_id,
    finalize_answer,
)
from app.services.research_limits import (
    DEFAULT_RESEARCH_LIMITS,
    FINALIZER_TIMEOUT_SECONDS,
    MAX_FOLLOWUP_QUERIES,
    MAX_FOLLOWUP_ROUNDS,
    MAX_FIRST_ROUND_QUERIES,
    MAX_MODEL_CALLS,
    MAX_POINTS,
    ResearchLimits,
    STAGE_BUDGET_SECONDS,
    StopReason,
)
from app.services.trace_identity import tenant_fingerprint

logger = structlog.get_logger(__name__)

#: 注入的检索内核：**一次子查询一次调用**，返回交付单元（折叠之后的一条 = 一节）。
#: 它自己不写归属索引、不记账、不发观测——那是外层每次调用各一次的活（ADR-0028）。
SearchCallable = Callable[[str], Awaitable[Sequence[Mapping[str, Any]]]]

#: 模型工厂（协程）：与已撤销的编排块那套 ``llm_factory`` 同形（ADR-0029）。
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
#:
#: 三个词里 ``none`` 是这一轮改造的全部意义（ADR-0029 决策三）：「材料里没有」必须是一个
#: **可表达**的输出，否则它只能靠「没被归纳进要点」来隐形，而隐形等于不存在。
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


def _gap_point_ids(coverage: Sequence["PointVerdict"]) -> tuple[str, ...]:
    """缺口 = 判定为 ``none`` 的那些要点编号。**唯一一处推导**（响应与状态机都读它）。

    ``unknown`` 不进缺口：不知道的时候既不该声明「材料不足」，也不该假装有支撑。
    抽成模块级函数是为了让这句话真的成立——它曾经在 ``ResearchOutcome.gaps`` 与
    ``_Run._gap_verdicts`` 里各写了一遍，而两处都声称自己是唯一来源。
    """

    return tuple(item.point_id for item in coverage if item.status == SUPPORT_NONE)


@dataclass(frozen=True)
class ResearchOutcome:
    """一次 Research 交回的东西：计划、材料、轮次计数、元数据、**一个**停止原因与最终回答。

    ``answer`` / ``citations`` 是**最终回答位**（票 #149）：``answer`` 是引用块的渲染串，
    ``citations`` 是被四条硬校验放行的那几块。任何一块不过校验 → 两者都回到 ``None`` / 空，
    材料与计划照给（ADR-0026 §3）。

    四个「不丢信息」的字段各有分工，谁也不许吞掉谁：

    * ``coverage``：**逐要点**的覆盖判定（票 #164），``gaps`` 是它里面状态为 ``none`` 的那些
      要点编号。它回答的是「材料里有没有支撑 P_i」，与 :attr:`evidence_state`（从核心片数
      算出来的三态完整度）**不是同一件事**：前者以**问题侧**的要点为基准，后者以材料侧的核心
      片为基准。两个都要有，因为它们能分开说「材料不够」与「答得不够」；
    * ``evidence_state``：三态完整度（``complete`` / ``partial`` / ``missing``），由核心片
      数算出来——「材料够不够」不能被 ``stop_reason``（那说的是**为什么停**）吞掉；
    * ``sub_search_degraded``：子检索自身降级的去重列表（一因一码，原样上交给外层写行）。

    ``answer_rejected_reason`` 是**内部**字段（不进响应）：它是四条硬校验与缺口闸的拒绝码，
    用于日志与用例断言「哪一种输入被哪一条挡住了」。响应里只有 ``answer = null``——调用方要
    的是「这次不生成」，不是「后端替你判了哪一条」。
    """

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

    @property
    def gaps(self) -> tuple[str, ...]:
        """缺口 = 判定为 ``none`` 的那些要点编号（推导见 :func:`_gap_point_ids`）。"""

        return _gap_point_ids(self.coverage)


# ─────────────────────────────────────────────────────────── 提示词


def _planner_system(limits: ResearchLimits) -> str:
    return (
        "你在为一次知识库受控研究做检索规划。给定用户的问题（以及可选的知识库范围语境）：\n"
        "1. 先判**意图（intent）**：如果这句话里没有任何想查的东西（只有标点、符号、感叹词、"
        "复读字符或纯情绪发泄而无具体信息需求），把 intent 设为 no_content、reason 用一句话说明，"
        "points 与 queries 留空，到此为止；只要问到了任何具体的事，intent 设为 search。\n"
        "2. 判定**路由（route）**：\n"
        "   - direct：单一事实、单一概念、单一规则或单错误码查询，只需 1 个原子要点和 1 次检索；"
        "若原句含口语或背景噪音，可在 rewritten_query 中给出 1 条 10~25 字的规范书面检索短句，否则留 null。\n"
        "   - parallel：多实体对比或彼此独立的多个方面，拆成 2~{max_points} 个无依赖根要点（depends_on=[]）。\n"
        "   - multihop：存在先后依赖的串行多跳问题（后续要点依赖前置要点查出的实体、错误码、版本或阈值），"
        "用 depends_on 标注前置要点序号（1-based，如 [1]）。\n"
        "3. 列出回答问题所需的全部原子要点（points），每个要点一句不超过 30 字的中文，"
        f"最多 {limits.max_points} 个；**不要为了省查询而少列要点**——要点列少了，缺口就永远不会出现。\n"
        "4. 为**每个无依赖根要点**（depends_on=[]）各给一条可直接检索的陈述句查询（queries），"
        f"绑定对应要点序号（从 1 起）；首轮最多执行 {limits.max_first_round_queries} 条查询。"
        "下游依赖要点不在首轮盲搜，留待上游事实查明后由补证阶段桥接检索。\n"
        "要求：只做检索规划，不生成答案正文，不输出切片 id 或文档 id；查询完全自包含，不使用「它/其/前者/后者」等指代词。"
    ).replace("{max_points}", str(limits.max_points))


def _judge_system(limits: ResearchLimits) -> str:
    return (
        "你在担任受控研究的覆盖判定与多跳桥接控制器。**「支撑」的定义：材料里能直接读出该事实**，"
        "不是「主题相关」——相关但读不出结论的材料不算支撑。\n"
        "给定问题、带依赖关系的要点清单（A1 起）、已知上游桥接事实（若有）以及已检索到的材料（带真实池序号）：\n"
        "1. 对**每一个要点**各给一条判定：status=supported 并列出能直接读出该事实的材料序号，"
        "同时用一句话提炼 concise 的 extracted_fact（供下游依赖要点使用的实体名、错误码、版本、规则名或关键数值）；"
        f"或 status={SUPPORT_NONE}（材料里没有能直接读出它的事实，materials 留空，extracted_fact 为 null）"
        f"——没有支撑时必须写 {SUPPORT_NONE}，绝不把「主题相关」算成 supported。\n"
        f"2. 对 status 为 {SUPPORT_NONE} 的要点，生成最多 {limits.max_followup_queries} 条定向补证查询"
        "（每条含 point、query、reason）：\n"
        "   - 若该要点是**已解锁的下游依赖要点**（其 depends_on 均已 supported），**必须**结合上游 "
        "extracted_fact 构造精确查询，reason 填 bridge_hop；\n"
        "   - 若为无依赖要点或换词补搜，reason 填 rephrase；若判断库中大概率无该信息，reason 填 absent_likely。\n"
        "要求：每个要点都必须有一条判定，一个都不许漏；只输出要点序号、状态、材料序号、extracted_fact 与查询文本；"
        "不要输出材料正文，不要输出切片 id，不要生成最终答案。"
    )


_PLANNER_SYSTEM = _planner_system(
    ResearchLimits(
        max_points=MAX_POINTS,
        max_first_round_queries=MAX_FIRST_ROUND_QUERIES,
        max_followup_rounds=MAX_FOLLOWUP_ROUNDS,
        max_followup_queries=MAX_FOLLOWUP_QUERIES,
        max_model_calls=MAX_MODEL_CALLS,
        stage_budget_seconds=STAGE_BUDGET_SECONDS,
    )
)

_JUDGE_SYSTEM = _judge_system(
    ResearchLimits(
        max_points=MAX_POINTS,
        max_first_round_queries=MAX_FIRST_ROUND_QUERIES,
        max_followup_rounds=MAX_FOLLOWUP_ROUNDS,
        max_followup_queries=MAX_FOLLOWUP_QUERIES,
        max_model_calls=MAX_MODEL_CALLS,
        stage_budget_seconds=STAGE_BUDGET_SECONDS,
    )
)


def build_planner_prompt(*, query: str, kb_context: str | None = None) -> str:
    """规划阶段的用户消息：原问题 + 可选的中性知识库范围语境（绝不含任何检索材料）。

    不给它任何材料是刻意的：规划发生在检索之前，此时手里没有任何材料；``kb_context`` 仅含
    知识库名称与描述（与 Stage 5/6 同源），帮助消歧通用术语而不引入任何语料正文。
    """

    cleaned = kb_context.strip() if isinstance(kb_context, str) else ""
    if cleaned:
        return f"问题：{query}\n知识库范围：{cleaned}"
    return f"问题：{query}"


def build_judge_prompt(
    *,
    query: str,
    points: Sequence[PlanPoint],
    materials: Sequence[Mapping[str, Any]],
    prior_verdicts: Sequence[PointVerdict] = (),
    latest_round_indices: Sequence[int] = (),
    supported_indices: Sequence[int] = (),
) -> str:
    """覆盖判定的用户消息：问题 + 依赖要点清单 + 已知桥接事实 + 优先级配额渲染的材料（带真实池序号）。

    材料带真实 1-based 池序号而不带 id：模型能表达的只有「第几条撑住了第几个要点」。正文按
    :data:`MAX_DECIDER_MATERIAL_CHARS` 优先级配额截断：最新补证轮材料 > 已确认支撑核心证据 >
    其余候选，截断只影响提示词，不影响交回给调用方的完整材料（「成本可以截断，材料不许截断」）。
    """

    point_lines = "\n".join(
        f"{point.point_id}. {point.text}"
        + (f" [依赖: {', '.join(point.depends_on)}]" if point.depends_on else "")
        for point in points
    )
    sections = [
        f"问题：{query}",
        f"要点清单：\n{point_lines}",
    ]
    bridge_facts = [
        f"- {verdict.point_id}：{verdict.extracted_fact}"
        for verdict in prior_verdicts
        if verdict.status == SUPPORT_SUPPORTED and verdict.extracted_fact
    ]
    if bridge_facts:
        sections.append("已知上游桥接事实：\n" + "\n".join(bridge_facts))
    rendered = _render_materials(
        materials,
        latest_round_indices=latest_round_indices,
        supported_indices=supported_indices,
    )
    sections.append(f"已检索到的材料（共 {len(materials)} 条，序号即真实池序号）：\n{rendered}")
    return "\n\n".join(sections)


def _render_materials(
    materials: Sequence[Mapping[str, Any]],
    *,
    latest_round_indices: Sequence[int] = (),
    supported_indices: Sequence[int] = (),
) -> str:
    """优先级配额渲染器：最新补证轮新材料 > 已确认支撑证据 > 其余候选；每条保留真实 1-based 池序号。

    截断只影响**提示词**，不影响交回给调用方的材料（``materials`` 里的正文逐字完整）：
    「成本可以截断，材料不许截断」。
    """

    total_count = len(materials)
    if total_count == 0:
        return ""

    seen: set[int] = set()
    p1: list[int] = []
    for idx in latest_round_indices:
        if 1 <= idx <= total_count and idx not in seen:
            seen.add(idx)
            p1.append(idx)

    p2: list[int] = []
    for idx in supported_indices:
        if 1 <= idx <= total_count and idx not in seen:
            seen.add(idx)
            p2.append(idx)

    p3: list[int] = [idx for idx in range(1, total_count + 1) if idx not in seen]

    ordered: list[tuple[int, int]] = (
        [(idx, 1) for idx in p1] + [(idx, 2) for idx in p2] + [(idx, 3) for idx in p3]
    )
    total_chars = sum(len(str(row.get("content") or "")) for row in materials)
    p1_chars = sum(len(str(materials[idx - 1].get("content") or "")) for idx in p1)
    budget = MAX_DECIDER_MATERIAL_CHARS

    lines: list[str] = []
    for index, priority in ordered:
        if budget <= 0:
            break
        row = materials[index - 1]
        content = str(row.get("content") or "")
        if total_chars <= MAX_DECIDER_MATERIAL_CHARS:
            item_limit = budget
        elif priority == 1:
            if p1_chars <= MAX_DECIDER_MATERIAL_CHARS:
                item_limit = budget
            else:
                item_limit = min(budget, max(1000, MAX_DECIDER_MATERIAL_CHARS // max(1, len(p1))))
        else:
            item_limit = min(budget, MAX_DECIDER_ITEM_CHARS)
        excerpt = content[:item_limit]
        budget -= len(excerpt)
        heading = str(row.get("heading_path") or "")
        title = str(row.get("title") or "")
        lines.append(f"{index}. 《{title}》{f' · {heading}' if heading else ''}\n{excerpt}")
    return "\n\n".join(lines)


# ─────────────────────────────────────────────────────────── 输出收敛（越界防护）


class _IllegalOutput(Exception):
    """模型输出不合法（结构不对 / 点到不存在的要点 / 查询为空）。只在本模块内部流转。

    「不合法」与「降级」是两件事：这里只负责认出来，**怎么退**由阶段自己决定——规划失败
    退回一次普通检索，判断失败停止补证（父 spec #138 C 段的两条降级出口）。
    """


def _as_int(value: Any) -> int | None:
    """只认真正的整数：``bool`` 是 ``int`` 的子类，得单独挡掉。"""

    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _field(raw: Any, name: str) -> Any:
    """从 ``BaseModel`` 或 ``dict`` 里取一个字段（两条形状都收，调用方不必分叉）。"""

    if isinstance(raw, dict):
        return raw.get(name)
    return getattr(raw, name, None)


def _normalize(text: str) -> str:
    """去重用的规范化：只收空白差异，不改字。

    不做大小写折叠或同义词归并——「这两条查询算不算同一条」如果要做语义判断，判断本身
    就需要一次模型调用，而这一轮的模型调用是有上限的。
    """

    return " ".join(text.split())


def _parse_dep_index(value: Any, *, total: int, self_index: int) -> int | None:
    """将 ``depends_on`` 里的单个依赖（``1`` / ``"A1"`` / ``"1"``）解析成 1-based 序号。"""

    idx: int | None = None
    if isinstance(value, int) and not isinstance(value, bool):
        idx = value
    elif isinstance(value, str):
        cleaned = value.strip().upper()
        if cleaned.startswith("A") and cleaned[1:].isdigit():
            idx = int(cleaned[1:])
        elif cleaned.isdigit():
            idx = int(cleaned)
    if idx is None or idx == self_index or not 1 <= idx <= total:
        return None
    return idx


def _break_cycles(deps_by_idx: dict[int, list[int]]) -> dict[int, tuple[str, ...]]:
    """保证依赖图为无环 DAG：用 DFS 剔除任何回边，确保至少存在 1 个无依赖根要点。"""

    # 0=unvisited, 1=visiting, 2=visited
    state: dict[int, int] = {idx: 0 for idx in deps_by_idx}
    cleaned: dict[int, list[int]] = {idx: [] for idx in deps_by_idx}

    def _dfs(node: int) -> None:
        state[node] = 1
        for dep in deps_by_idx[node]:
            if state[dep] == 1:
                # 回边构成环：丢弃该依赖边以保持 DAG 有效。
                continue
            cleaned[node].append(dep)
            if state[dep] == 0:
                _dfs(dep)
        state[node] = 2

    for node in sorted(deps_by_idx):
        if state[node] == 0:
            _dfs(node)

    return {
        node: tuple(f"A{dep}" for dep in dict.fromkeys(cleaned[node])) for node in sorted(cleaned)
    }


def _coerce_points(raw: Any, *, max_points: int = MAX_POINTS) -> list[PlanPoint]:
    """要点：支持旧版 ``list[str]`` 与新版 ``list[{text, depends_on}]``，规范化为无环 DAG。"""

    items = _field(raw, "points")
    if not isinstance(items, list):
        raise _IllegalOutput("points is not a list")

    raw_entries: list[tuple[str, Sequence[Any]]] = []
    for item in items:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if isinstance(item, dict):
            text = item.get("text")
            raw_deps = item.get("depends_on")
            deps: Sequence[Any] = raw_deps if isinstance(raw_deps, list) else ()
        else:
            text = item
            deps = ()
        if not isinstance(text, str) or not text.strip():
            raise _IllegalOutput("a point is not a non-empty text")
        raw_entries.append((text.strip(), deps))
    if not raw_entries:
        raise _IllegalOutput("no usable point")

    kept = raw_entries[:max_points]
    total = len(kept)
    deps_by_idx: dict[int, list[int]] = {}
    for index, (_text, raw_deps) in enumerate(kept, start=1):
        parsed = [
            dep_idx
            for dep_val in raw_deps
            if (dep_idx := _parse_dep_index(dep_val, total=total, self_index=index)) is not None
        ]
        deps_by_idx[index] = parsed

    dag_deps = _break_cycles(deps_by_idx)
    return [
        PlanPoint(point_id=f"A{index}", text=text, depends_on=dag_deps[index])
        for index, (text, _deps) in enumerate(kept, start=1)
    ]


def _coerce_query_items(raw: Any) -> list[tuple[int, str]]:
    """把 ``queries`` 收成「(要点序号, 查询文本)」，结构不对就抛。

    这里**不判序号越界**：越界与否要看要点清单有多长，那是调用方（:func:`_bound_queries`）
    才知道的事。
    """

    items = _field(raw, "queries")
    if items is None:
        raise _IllegalOutput("no queries field")
    if not isinstance(items, list):
        raise _IllegalOutput("queries is not a list")

    pairs: list[tuple[int, str]] = []
    for item in items:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise _IllegalOutput("a query entry is not an object")
        point = _as_int(item.get("point"))
        if point is None:
            raise _IllegalOutput("a query has no point number")
        text = item.get("query")
        if not isinstance(text, str) or not text.strip():
            raise _IllegalOutput("a query is empty")
        pairs.append((point, text.strip()))
    return pairs


def _bound_queries(
    pairs: Sequence[tuple[int, str]],
    *,
    points: Sequence[PlanPoint],
    round_no: int,
    limit: int | None = None,
) -> list[PlanQuery]:
    """按要点清单判越界、去重、截断到上限，产出**绑定好的**查询。

    三条判定写在一处，因为它们必须同时成立：

    1. **点到不存在的要点 = 输出不合法。** 序号不在 ``1..len(points)`` 的查询没有归属，
       它既不能进计划（计划里每条查询都绑定要点），也不该被猜成「绑定到第一条」；
    2. **重复查询只留一条。** 同一条查询跑两遍不会得到两份材料（内核是确定性的），
       只会多烧一次检索与一次嵌入；
    3. **超过上限按上限截断。** 上限是成本保证；截断后的清单就是实际执行、也是响应里
       返回的那一份，所以「计划 = 跑过的东西」这件事在结构上成立。
    """

    cap = (
        limit
        if limit is not None
        else (MAX_FIRST_ROUND_QUERIES if round_no == 1 else MAX_FOLLOWUP_QUERIES)
    )
    seen: set[str] = set()
    bound: list[PlanQuery] = []
    for point, text in pairs:
        if not 1 <= point <= len(points):
            raise _IllegalOutput("a query points at a point that does not exist")
        key = _normalize(text)
        if key in seen:
            continue
        seen.add(key)
        bound.append(PlanQuery(point_id=points[point - 1].point_id, query=text, round=round_no))
    if len(bound) > cap:
        logger.warning("research queries over the cap", wanted=len(bound), kept=cap, round=round_no)
        bound = bound[:cap]
    return bound


def _ensure_every_point_queried(
    pairs: Sequence[tuple[int, str]],
    *,
    points: Sequence[PlanPoint],
    target_indices: Sequence[int] | None = None,
) -> list[tuple[int, str]]:
    """**每个目标要点（缺省为全部要点，DAG 模式下为无依赖根要点）都要有一条绑定它的检索查询**；缺的用要点正文补上。"""

    if not pairs:
        # **一条查询都没有**与「漏了几条」是两件事：前者是模型没按格式给输出（整份计划不成立），
        # 后者只需补齐。所以这里不补，把空清单交回调用方去拒。
        return []
    targets = (
        list(target_indices) if target_indices is not None else list(range(1, len(points) + 1))
    )
    queried = {point for point, _text in pairs}
    filled = list(pairs)
    for index in targets:
        if index not in queried:
            filled.append((index, points[index - 1].text))
    return filled


def _plan_route(raw: Any) -> str:
    """提取规划路由；旧版替身缺省未填时统一回落 ``parallel``。"""

    value = _field(raw, "route")
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned in (ROUTE_DIRECT, ROUTE_PARALLEL, ROUTE_MULTIHOP):
            return cleaned
    return ROUTE_PARALLEL


def _plan_rewritten_query(raw: Any) -> str | None:
    value = _field(raw, "rewritten_query")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _plan_intent(raw: Any) -> tuple[str, str | None]:
    """从规划输出里取意图判定 ``(intent, reason)``；取不到就是 ``("search", None)``。

    与 :func:`_coerce_plan` 分开的**唯一理由**：规划失败（``_IllegalOutput``）要走
    ``50003``（客户可重试），而「问题里没有内容」要走 ``20033``（客户该改问题）。两件
    事混在一个 try 里，后者就会被翻成前者——调用方从此分不清该重试还是该换问法。

    模型给的是 dict / BaseModel / 别的形状都行：这里只挑两个可选字段，缺省即放行。
    """

    if isinstance(raw, ResearchPlan):
        return raw.intent, raw.reason
    if isinstance(raw, BaseModel):
        payload: Mapping[str, Any] = raw.model_dump()
    elif isinstance(raw, Mapping):
        payload = raw
    else:
        return INTENT_SEARCH, None
    intent = payload.get("intent")
    reason = payload.get("reason")
    if intent == INTENT_NO_CONTENT:
        return INTENT_NO_CONTENT, reason if isinstance(reason, str) else None
    return INTENT_SEARCH, None


def _coerce_plan(
    raw: Any,
    *,
    max_points: int = MAX_POINTS,
    max_first_round_queries: int = MAX_FIRST_ROUND_QUERIES,
) -> tuple[str, list[PlanPoint], list[PlanQuery]]:
    """规划输出 → (路由, 要点清单, 首轮查询)。任一处不合法都抛 :class:`_IllegalOutput`。"""

    points = _coerce_points(raw, max_points=max_points)
    route = _plan_route(raw)
    rewritten_query = _plan_rewritten_query(raw)

    raw_queries_field = _field(raw, "queries")
    if route == ROUTE_DIRECT and len(points) == 1:
        # 仍校验模型显式给出的 queries 序号，防止越界指向不存在的要点
        pairs: list[tuple[int, str]] = (
            _coerce_query_items(raw) if raw_queries_field is not None else []
        )
        for point_idx, _text in pairs:
            if not 1 <= point_idx <= len(points):
                raise _IllegalOutput("a query points at a point that does not exist")
        if rewritten_query is not None:
            queries = [PlanQuery(point_id=points[0].point_id, query=rewritten_query, round=1)]
        else:
            queries = _bound_queries(pairs, points=points, round_no=1, limit=1)
        if not queries:
            raise _IllegalOutput("a plan without queries")
        return ROUTE_DIRECT, points, queries

    has_dependencies = any(bool(point.depends_on) for point in points)
    if route == ROUTE_DIRECT and len(points) > 1:
        route = ROUTE_MULTIHOP if has_dependencies else ROUTE_PARALLEL

    raw_pairs = _coerce_query_items(raw)
    for point_idx, _text in raw_pairs:
        if not 1 <= point_idx <= len(points):
            raise _IllegalOutput("a query points at a point that does not exist")

    if has_dependencies:
        root_indices = [idx for idx, point in enumerate(points, start=1) if not point.depends_on]
        root_set = set(root_indices)
        root_pairs = [(p, q) for p, q in raw_pairs if p in root_set]
        # 若模型给的查询全落在下游（罕见）但确实有查询，回退到用各根要点文本发起首轮检索；
        # 若模型压根没给查询（raw_pairs 为空），仍按非法计划拒绝。
        if raw_pairs and not root_pairs:
            root_pairs = [(idx, points[idx - 1].text) for idx in root_indices]
        pairs = _ensure_every_point_queried(root_pairs, points=points, target_indices=root_indices)
    else:
        pairs = _ensure_every_point_queried(raw_pairs, points=points)

    queries = _bound_queries(pairs, points=points, round_no=1, limit=max_first_round_queries)
    if not queries:
        raise _IllegalOutput("a plan without queries")
    return route, points, queries


def _coerce_judged_queries(raw: Any) -> list[tuple[int, str]]:
    """判定里的补证查询：**字段缺省等于「没有补证查询」**（不是「模型没答」）。

    与规划阶段相反：规划没给查询 = 计划不成立（一份没法执行的计划），而判定没给查询只是
    「我想不出更好的说法」——结论仍然有效，缺口照样成立。两者共用一个 ``_coerce_query_items``
    会把这个区别抹掉，所以这条分叉写在这里而不是写在那个函数里。
    """

    if _field(raw, "queries") is None:
        return []
    return _coerce_query_items(raw)


def _material_orders(value: Any) -> list[int]:
    """判定里的材料序号列表：只认真正的整数（``bool`` 是 ``int`` 的子类，得单独挡掉）。"""

    if value is None:
        return []
    if not isinstance(value, list):
        raise _IllegalOutput("materials is not a list")
    orders: list[int] = []
    for item in value:
        order = _as_int(item)
        if order is None:
            raise _IllegalOutput("a material order is not an integer")
        orders.append(order)
    return orders


def _coerce_coverage(
    raw: Any, *, points: Sequence[PlanPoint], material_count: int
) -> list[PointVerdict]:
    """覆盖判定输出 → 逐要点结论（按要点顺序）。不合法就抛 :class:`_IllegalOutput`。

    五条判定写在一处，因为它们必须同时成立（任何一条松掉，``coverage`` 就不再可信）：

    1. **每个要点都要有一条结论**。漏答不能猜成 ``supported``（乐观），也不能猜成 ``none``
       （凭空造缺口）——两种猜测都在替模型回答它没回答的问题；
    2. **一个要点只能有一条结论**：两条结论时不知道该信哪一条；
    3. **序号必须在范围内**：要点序号对着计划清单，材料序号对着**判定当时**的材料池（材料池
       只追加，所以这些序号在补证之后仍然指向同一条材料，可以直接当证据编号用）；
    4. **状态必须自证**：``supported`` 必须给材料序号（「有支撑」要有指向），``none`` 必须一条
       都不给（「没有支撑」不许挂着材料）；
    5. 结论按要点顺序返回——响应里的 ``coverage.points`` 因此与 ``plan.points`` 同序，
       调用方不必自己排序。
    """

    items = _field(raw, "points")
    if items is None:
        raise _IllegalOutput("no coverage verdicts")
    if not isinstance(items, list):
        raise _IllegalOutput("coverage verdicts is not a list")

    seen: dict[int, PointVerdict] = {}
    for item in items:
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if not isinstance(item, dict):
            raise _IllegalOutput("a verdict is not an object")
        order = _as_int(item.get("point"))
        if order is None or not 1 <= order <= len(points):
            raise _IllegalOutput("a verdict points at a point that does not exist")
        if order in seen:
            raise _IllegalOutput("a point has two verdicts")
        status = item.get("status")
        if status not in (SUPPORT_SUPPORTED, SUPPORT_NONE):
            raise _IllegalOutput("a verdict has an unknown status")
        orders = _material_orders(item.get("materials"))
        if any(not 1 <= index <= material_count for index in orders):
            raise _IllegalOutput("a verdict points beyond the material pool")
        if status == SUPPORT_SUPPORTED and not orders:
            raise _IllegalOutput("a supported verdict without materials")
        if status == SUPPORT_NONE and orders:
            raise _IllegalOutput("a none verdict carrying materials")
        raw_fact = item.get("extracted_fact")
        extracted_fact = (
            raw_fact.strip()
            if status == SUPPORT_SUPPORTED and isinstance(raw_fact, str) and raw_fact.strip()
            else None
        )
        seen[order] = PointVerdict(
            point_id=points[order - 1].point_id,
            status=status,
            evidence_ids=tuple(evidence_id(index) for index in sorted(set(orders))),
            extracted_fact=extracted_fact,
        )

    if len(seen) != len(points):
        raise _IllegalOutput("a point without a verdict")
    return [seen[index] for index in range(1, len(points) + 1)]


# ─────────────────────────────────────────────────────────── 材料


def _confidence_score(row: Mapping[str, Any]) -> tuple[int, float]:
    """提取轮内融合与 Tier 1 排序置信键 ``(has_rerank_score, value)``。"""

    for bucket, field in ((1, "rerank_score"), (0, "score")):
        value = row.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            as_float = float(value)
            if math.isfinite(as_float):
                return (bucket, as_float)
    return (0, 0.0)


def material_key(row: Mapping[str, Any]) -> str:
    """一条材料的身份：优先 ``(section_id, section_part)``，无 ``section_id`` 时退化到 ``chunk_id``。

    超长叶子节在索引期会拆成多段（``section_part=0, 1, ...``），共享同一个 ``section_id``；
    带入 ``section_part`` 后，首轮与补证轮命中同一节的不同段不会互相吞掉（#269）。
    """

    section_id = row.get("section_id")
    if isinstance(section_id, str) and section_id:
        raw_part = row.get("section_part")
        part = raw_part if isinstance(raw_part, int) and not isinstance(raw_part, bool) else 0
        return f"{section_id}#{part}"
    chunk_id = row.get("chunk_id")
    if isinstance(chunk_id, str) and chunk_id:
        return chunk_id
    return ""


# ─────────────────────────────────────────────────────────── 状态机


async def _default_llm_factory() -> Any:
    """惰性 import：Research 关着时不为一项没开的能力付 import 代价。

    第 13 步起只有 ``default`` 一个角色：规划 / 判定 / 复查 / 生成四阶段共用它，
    不再有「快模型 / 强模型」两条装配路径。
    """

    from app.providers.llm import get_llm_provider

    return await get_llm_provider()


class _Run:
    """一次 Research 的全部状态与五步的固定序列。

    做成对象而不是一串局部变量：五步之间要共享「已交付的材料」「已跑过的查询」「已经
    用掉几次模型调用」这些事实，而它们**必须只有一个来源**（同一个集合既用于去重又用于
    判重，才不会出现「材料里有、判重时看不见」这类分叉）。
    """

    def __init__(
        self,
        *,
        query: str,
        tenant_id: str,
        search: SearchCallable,
        llm_factory: LLMFactory | None,
        sub_search_degraded: Sequence[str],
        clock: Clock,
        limits: ResearchLimits | None = None,
        kb_context: str | None = None,
    ) -> None:
        self.query = query
        self.tenant_id = tenant_id
        self.search = search
        self.llm_factory = llm_factory or _default_llm_factory
        self.clock = clock
        self.kb_context: str | None = (
            kb_context.strip() or None if isinstance(kb_context, str) else None
        )
        self.limits: ResearchLimits = (
            limits
            if limits is not None
            else ResearchLimits(
                max_points=MAX_POINTS,
                max_first_round_queries=MAX_FIRST_ROUND_QUERIES,
                max_followup_rounds=MAX_FOLLOWUP_ROUNDS,
                max_followup_queries=MAX_FOLLOWUP_QUERIES,
                max_model_calls=MAX_MODEL_CALLS,
                stage_budget_seconds=STAGE_BUDGET_SECONDS,
            )
        )

        self.route: str = ROUTE_PARALLEL
        self._is_direct_fast_path: bool = False
        self.points: list[PlanPoint] = []
        self.queries: list[PlanQuery] = []
        self.materials: list[dict[str, Any]] = []
        self.coverage: list[PointVerdict] = []
        self.searches = 0
        self.followup_rounds = 0
        self.model_calls = 0
        self.answer: str | None = None
        self.citations: tuple[dict[str, Any], ...] = ()
        self.evidence_state: str = COMPLETENESS_MISSING
        self.answer_rejected_reason: str | None = None

        # 子检索的降级原因是**它自己**交上来的（内核一条固定串，外层收成列表）：这里只
        # 持有那个序列的引用，收尾时才去重——检索发生在 `_stages` 里，构造时它还空着。
        self._sub_search_degraded: Sequence[str] = sub_search_degraded
        self._judged = False
        self._delivered: set[str] = set()
        self._material_rounds: list[int] = []
        self._latest_round: int = 1
        self._next_round_no: int = 2
        self._next_proposed: list[PlanQuery] = []
        self._tier1_count: int = 0
        self._provider: Any = None
        self._started = clock()

    # ── 五步的固定序列 ──

    async def execute(self) -> ResearchOutcome:
        reason = await self._stages()
        # 最终回答位：**进入新阶段前的最后一次阶段预算检查**（父 spec 点名的两处之一）。
        # 预算已经用尽时**不进这一阶段**：与前面每一个阶段同一个规矩——阶段间检查挡的是
        # 「还没开始的阶段」，而「生成」就是一个阶段（它还会花掉一次模型调用）。
        # 若已有覆盖判定，先按「Tier 1 支撑核心证据 → Tier 2 剩余候选」重排材料并同步重映射 E1..En，
        # 确保无论后续是否进入 Finalizer，交付材料与 coverage 编号都完全一致。
        if self._judged and not self._is_direct_fast_path and self.materials:
            self._compact_materials_by_support()
        gate = self._budget_stop()
        if gate is not None:
            reason = gate
        else:
            await self._finalize()
            if self._is_direct_fast_path and self.points:
                if self.answer is not None:
                    supported_eids: list[str] = []
                    seen_eids: set[str] = set()
                    for citation in self.citations:
                        if citation.get("status") == STATUS_SUPPORTED:
                            for eid in citation.get("evidence_ids") or ():
                                if eid not in seen_eids:
                                    seen_eids.add(eid)
                                    supported_eids.append(eid)
                    if supported_eids:
                        supported_eids.sort(
                            key=lambda item: (
                                int(item[1:]) if item.startswith("E") and item[1:].isdigit() else 0
                            )
                        )
                        self.coverage = [
                            PointVerdict(
                                point_id=self.points[0].point_id,
                                status=SUPPORT_SUPPORTED,
                                evidence_ids=tuple(supported_eids),
                            )
                        ]
                        self._judged = True
                    else:
                        self.coverage = [
                            PointVerdict(point_id=self.points[0].point_id, status=SUPPORT_NONE)
                        ]
                        self._judged = True
                        if reason is StopReason.EVIDENCE_COMPLETE:
                            reason = StopReason.NO_NEW_EVIDENCE
                elif not self._judged:
                    # direct 快路径跳过独立覆盖判定、由 Finalizer 反推支撑；
                    # 若 Finalizer 触发 AnswerRejected（answer=None），则要点支撑状态未获核验（unknown），
                    # 且绝不可继续报告 EVIDENCE_COMPLETE。
                    self.coverage = [
                        PointVerdict(point_id=self.points[0].point_id, status=SUPPORT_UNKNOWN)
                    ]
                    self._judged = True
                    if reason is StopReason.EVIDENCE_COMPLETE:
                        reason = StopReason.NO_NEW_EVIDENCE
        return self._outcome(reason)

    async def _stages(self) -> StopReason:
        # ① 规划。模型调用失败即整单 50003（第 13 步），不再退回原问题伪装有结果。
        await self._plan()

        # 快路径（route=="direct" 且单要点）：1 次检索后直通最终引用块合成（全链路仅 2 次 LLM 调用）。
        if self.route == ROUTE_DIRECT and len(self.points) == 1:
            self._is_direct_fast_path = True
            await self._parallel(self.queries)
            gate = self._budget_stop()
            if gate is not None:
                return gate
            if not self.materials:
                self.coverage = [
                    PointVerdict(point_id=self.points[0].point_id, status=SUPPORT_NONE)
                ]
                self._judged = True
                return StopReason.NO_NEW_EVIDENCE
            return StopReason.EVIDENCE_COMPLETE

        # ② 并行检索：每条首轮查询各跑一次内核，按轮转共识融合并入材料池。
        await self._parallel(self.queries, round_no=1)

        # 阶段间检查（覆盖判定前）：预算或模型调用用尽 → 不进新阶段，材料照给。
        gate = self._budget_stop()
        if gate is not None:
            return gate

        # ③ 覆盖判定（逐要点 + 桥接事实抽取）。模型调用失败即整单 50003。
        verdicts, proposed = await self._judge(round_no=2)
        self.coverage = list(verdicts)
        self._judged = True
        if not self._gap_verdicts():
            return StopReason.EVIDENCE_COMPLETE

        # ④ 迭代定向补证与多跳桥接循环（最多 max_followup_rounds 轮，默认 2 轮支持 2~3 跳链）。
        if self.limits.max_followup_rounds <= 0:
            return StopReason.MAX_ROUNDS

        for hop in range(self.limits.max_followup_rounds):
            next_round = hop + 2
            targeted = self._targeted_followup(proposed, round_no=next_round)
            fresh = self._fresh(targeted)[: self.limits.max_followup_queries]
            if not fresh:
                return StopReason.DUPLICATE_QUERY

            # 阶段间检查（补证前）。
            gate = self._budget_stop()
            if gate is not None:
                return gate

            added = await self._parallel(fresh, followup=True, round_no=next_round)
            self._settle_after_followup(fresh, added)
            if not sum(added):
                return StopReason.NO_NEW_EVIDENCE

            # ⑤ 复查：补证捞回新材料后，重评全部未支撑要点（支持跨要点与下游桥接解锁）。
            gate = self._budget_stop()
            if gate is not None:
                return gate
            self._next_round_no = next_round + 1
            self._next_proposed = []
            await self._rejudge()
            proposed = list(self._next_proposed)

            if not self._gap_verdicts():
                return StopReason.EVIDENCE_COMPLETE

        return StopReason.MAX_ROUNDS

    # ── ① 规划 ──

    async def _plan(self) -> None:
        """拆要点与子查询；模型调用失败 → 整单 50003（客户重试）。

        规划这一步顺手带着意图判定（``ResearchPlan.intent``）：判成 ``no_content`` 时在
        **任何子检索之前**抛 ``20033``——Research 一次要花 3~4 次模型调用与几十秒，
        为一句「啊啊啊」付这笔钱、再拿规划器自述的要点当证据，是这一步要根治的现象。
        判定放在 ``try`` 之外：``20033`` 被那个 ``except Exception`` 包住就会翻成
        ``50003``，调用方从此分不清「该换问法」与「该重试」。
        """

        try:
            raw = await self._call(
                ResearchPlan,
                _planner_system(self.limits),
                build_planner_prompt(query=self.query, kb_context=self.kb_context),
            )
        except Exception as exc:  # noqa: BLE001 - 统一翻成可重试的业务失败
            upstream = extract_upstream_error(exc)
            logger.warning(
                "research planning model call failed",
                tenant=tenant_fingerprint(self.tenant_id),
                stage="plan",
                error=type(exc).__name__,
                **(upstream.log_fields() if upstream is not None else {}),
            )
            raise AppError(
                ErrorCode.MODEL_CALL_FAILED,
                data=upstream_error_data(upstream) if upstream is not None else None,
            ) from exc

        # 意图判定**先于**计划校验，且在两段 ``try`` 之间：判成 ``no_content`` 时计划本来
        # 就是空的（模型按提示词留空点与查询），先校验会把它当成「一份没法执行的计划」翻成
        # 50003；而后面的 ``except`` 会把这个 20033 一起翻成 50003。
        intent, reason = _plan_intent(raw)
        ensure_search_intent(intent=intent, reason=reason)

        try:
            route, points, queries = _coerce_plan(
                raw,
                max_points=self.limits.max_points,
                max_first_round_queries=self.limits.max_first_round_queries,
            )
        except Exception as exc:  # noqa: BLE001 - 形状不合法 = 这次模型回答没法用
            logger.warning(
                "research plan output rejected",
                tenant=tenant_fingerprint(self.tenant_id),
                stage="plan",
                error=type(exc).__name__,
            )
            raise AppError(ErrorCode.MODEL_CALL_FAILED) from exc

        self.route = route
        self.points = points
        self.queries.extend(queries)

    # ── ② / ④ 并行检索（跨查询轮转 + 共识融合）──

    async def _parallel(
        self, queries: Sequence[PlanQuery], *, followup: bool = False, round_no: int = 1
    ) -> list[int]:
        """并行跑一批查询，按「轮转 + 跨流共识度 + 重排分」融合入材料池，返回各查询新增条数。"""

        batches = await asyncio.gather(*(self._search_one(item.query) for item in queries))
        added = self._merge_batches(batches, round_no=round_no)
        self._latest_round = round_no
        if followup:
            self.followup_rounds += 1
            self.queries.extend(queries)
        return added

    async def _search_one(self, sub_query: str) -> list[dict[str, Any]]:
        """一次子查询 = 一次内核调用。**不中断**：预算在阶段边界上判，不在这里。"""

        rows = [dict(row) for row in await self.search(sub_query)]
        self.searches += 1
        return rows

    def _merge_batches(
        self, batches: Sequence[Sequence[Mapping[str, Any]]], *, round_no: int
    ) -> list[int]:
        """按「跨流共识度 → 重排分/排序分 → 流序号」在每个轮转名次层内排序并去重并入材料池。"""

        added = [0 for _ in batches]
        if not batches:
            return added

        # 预统计本轮各交付单元的跨流共识度与有效流序列
        streams: list[list[tuple[str, Mapping[str, Any]]]] = []
        consensus_count: dict[str, int] = {}
        for batch in batches:
            stream_rows: list[tuple[str, Mapping[str, Any]]] = []
            seen_in_stream: set[str] = set()
            for row in batch:
                key = material_key(row)
                if not key:
                    continue
                stream_rows.append((key, row))
                if key not in seen_in_stream:
                    seen_in_stream.add(key)
                    consensus_count[key] = consensus_count.get(key, 0) + 1
            streams.append(stream_rows)

        cursors = [0 for _ in streams]
        while True:
            # 每条流各取下一条尚未交付的候选
            round_candidates: dict[str, tuple[int, tuple[int, float], Mapping[str, Any]]] = {}
            for stream_idx, entries in enumerate(streams):
                cursor = cursors[stream_idx]
                while cursor < len(entries):
                    key, row = entries[cursor]
                    cursor += 1
                    if key in self._delivered:
                        continue
                    conf = _confidence_score(row)
                    existing = round_candidates.get(key)
                    if existing is None or conf > existing[1]:
                        round_candidates[key] = (
                            stream_idx if existing is None else existing[0],
                            conf,
                            row,
                        )
                    break
                cursors[stream_idx] = cursor

            if not round_candidates:
                break

            ranked = sorted(
                round_candidates.items(),
                key=lambda item: (
                    -consensus_count.get(item[0], 1),
                    -item[1][1][0],
                    -item[1][1][1],
                    item[1][0],
                ),
            )
            for key, (stream_idx, _conf, row) in ranked:
                if key in self._delivered:
                    continue
                self._delivered.add(key)
                self.materials.append(dict(row))
                self._material_rounds.append(round_no)
                added[stream_idx] += 1

        return added

    # ── ③ 覆盖判定与多跳桥接控制器 ──

    def _latest_round_material_indices(self) -> list[int]:
        """最新一轮新捞回材料的 1-based 池序号（首轮无历史轮次时不额外重排）。"""

        if self._latest_round <= 1 or len(self._material_rounds) != len(self.materials):
            return []
        return [
            idx for idx, r in enumerate(self._material_rounds, start=1) if r == self._latest_round
        ]

    def _supported_material_indices(self) -> list[int]:
        """已被历史判定确认为支撑证据的 1-based 池序号。"""

        indices: list[int] = []
        seen: set[int] = set()
        for verdict in self.coverage:
            if verdict.status != SUPPORT_SUPPORTED:
                continue
            for eid in verdict.evidence_ids:
                if eid.startswith("E") and eid[1:].isdigit():
                    idx = int(eid[1:])
                    if 1 <= idx <= len(self.materials) and idx not in seen:
                        seen.add(idx)
                        indices.append(idx)
        return indices

    async def _judge(self, *, round_no: int = 2) -> tuple[list[PointVerdict], list[PlanQuery]]:
        """逐要点判定「材料里有没有直接读出它的事实」，并产出定向补证查询。

        模型调用失败 → 整单 50003（第 13 步）：整份判定作废比采信半份预测好，
        而「半份结果 + 一条降级标记」会让调用方误以为这次真的判过。
        """

        try:
            raw = await self._call(
                CoverageJudgement,
                _judge_system(self.limits),
                build_judge_prompt(
                    query=self.query,
                    points=self.points,
                    materials=self.materials,
                    prior_verdicts=self.coverage,
                    latest_round_indices=self._latest_round_material_indices(),
                    supported_indices=self._supported_material_indices(),
                ),
            )
            verdicts = _coerce_coverage(raw, points=self.points, material_count=len(self.materials))
            queries = _bound_queries(
                _coerce_judged_queries(raw),
                points=self.points,
                round_no=round_no,
                limit=self.limits.max_followup_queries,
            )
        except Exception as exc:  # noqa: BLE001 - 统一翻成可重试的业务失败
            upstream = extract_upstream_error(exc)
            logger.warning(
                "research coverage judgement model call failed",
                tenant=tenant_fingerprint(self.tenant_id),
                stage="judge",
                error=type(exc).__name__,
                **(upstream.log_fields() if upstream is not None else {}),
            )
            raise AppError(
                ErrorCode.MODEL_CALL_FAILED,
                data=upstream_error_data(upstream) if upstream is not None else None,
            ) from exc
        return verdicts, queries

    def _gap_verdicts(self) -> tuple[str, ...]:
        """缺口的要点编号（推导见 :func:`_gap_point_ids`，这里只是转调）。"""

        return _gap_point_ids(self.coverage)

    def _is_point_unlocked(self, point: PlanPoint, supported_ids: set[str]) -> bool:
        return all(dep in supported_ids for dep in point.depends_on)

    def _targeted_followup(
        self, proposed: Sequence[PlanQuery], *, round_no: int = 2
    ) -> list[PlanQuery]:
        """补证查询：只留绑在缺口要点上的，优先已解锁的下游依赖要点，缺查询的已解锁要点以要点文本兜底。"""

        gaps = self._gap_verdicts()
        gap_ids = set(gaps)
        supported_ids = {
            item.point_id for item in self.coverage if item.status == SUPPORT_SUPPORTED
        }
        point_by_id = {point.point_id: point for point in self.points}

        filtered = [
            PlanQuery(point_id=item.point_id, query=item.query, round=round_no)
            for item in proposed
            if item.point_id in gap_ids
        ]
        if len(filtered) != len(proposed):
            logger.warning(
                "research followup retargeted",
                tenant=tenant_fingerprint(self.tenant_id),
                dropped=len(proposed) - len(filtered),
            )

        # 已解锁要点优先于仍被上游阻塞的下游要点
        unlocked_kept = [
            item
            for item in filtered
            if self._is_point_unlocked(point_by_id[item.point_id], supported_ids)
        ]
        blocked_kept = [
            item
            for item in filtered
            if not self._is_point_unlocked(point_by_id[item.point_id], supported_ids)
        ]
        kept = unlocked_kept + blocked_kept

        seen = {_normalize(item.query) for item in kept}
        queried = {item.point_id for item in kept}
        unlocked_gaps = [
            pid for pid in gaps if self._is_point_unlocked(point_by_id[pid], supported_ids)
        ]
        fallback_targets = unlocked_gaps if unlocked_gaps else list(gaps)
        for point_id in fallback_targets:
            if point_id in queried:
                continue
            text = point_by_id[point_id].text
            key = _normalize(text)
            if key in seen:
                continue
            seen.add(key)
            kept.append(PlanQuery(point_id=point_id, query=text, round=round_no))
        return kept

    def _settle_after_followup(self, queries: Sequence[PlanQuery], added: Sequence[int]) -> None:
        """补证之后只要捞回任何新材料（``sum(added) > 0``），把全部 ``none`` 要点标记为 ``unknown`` 以供全量重判。

        这样当某条补证或桥接查询顺带捞回关联要点的证据时，所有未支撑要点都有机会在复判中被救回，
        不再被锁定在单条查询自身的 ``added > 0``（#269）；而若一条新材料都没捞到，所有缺口原样保持 ``none``。
        """

        if not sum(added):
            return
        self.coverage = [
            PointVerdict(
                item.point_id,
                SUPPORT_UNKNOWN,
                item.evidence_ids,
                item.extracted_fact,
            )
            if item.status == SUPPORT_NONE
            else item
            for item in self.coverage
        ]

    async def _rejudge(self) -> None:
        """⑤ 复查：补证捞到新材料后，将全部 ``unknown`` 要点送回覆盖判定与桥接控制器。

        合并仍保持对 ``supported`` 单调：已经 ``supported`` 的要点保住原判与桥接事实，
        所有 ``unknown`` 要点落成新的 ``supported`` / ``none``，并缓存下一跳补证建议。
        """

        if not any(item.status == SUPPORT_UNKNOWN for item in self.coverage):
            return
        verdicts, proposed = await self._judge(round_no=self._next_round_no)
        self._next_proposed = proposed
        second = {item.point_id: item for item in verdicts}
        merged: list[PointVerdict] = []
        for item in self.coverage:
            if item.status == SUPPORT_UNKNOWN:
                merged.append(second.get(item.point_id, item))
            elif item.status == SUPPORT_SUPPORTED:
                updated = second.get(item.point_id)
                fact = item.extracted_fact or (
                    updated.extracted_fact if updated is not None else None
                )
                merged.append(
                    PointVerdict(
                        point_id=item.point_id,
                        status=item.status,
                        evidence_ids=item.evidence_ids,
                        extracted_fact=fact,
                    )
                )
            else:
                merged.append(item)
        self.coverage = merged

    def _compact_materials_by_support(self) -> None:
        """支撑优先材料重排（Tier 1 → Tier 2），并同步重映射 ``coverage[].evidence_ids``。

        * Tier 1：被覆盖判定确认为 ``supported`` 的核心证据（按要点顺序 ``A1..Ak``，要点内按重排/排序分降序）；
        * Tier 2：其余材料按融合原序跟随。
        重排发生在 Finalizer 之前，使交付材料、``coverage`` 与引用块共用同一套 ``E1..En`` 编号。
        """

        tier1_indices: list[int] = []
        tier1_seen: set[int] = set()
        for verdict in self.coverage:
            if verdict.status != SUPPORT_SUPPORTED:
                continue
            point_indices: list[int] = []
            for eid in verdict.evidence_ids:
                if eid.startswith("E") and eid[1:].isdigit():
                    old_idx = int(eid[1:]) - 1
                    if 0 <= old_idx < len(self.materials) and old_idx not in tier1_seen:
                        point_indices.append(old_idx)
            point_indices.sort(
                key=lambda i: (
                    -_confidence_score(self.materials[i])[0],
                    -_confidence_score(self.materials[i])[1],
                    i,
                )
            )
            for old_idx in point_indices:
                tier1_seen.add(old_idx)
                tier1_indices.append(old_idx)

        tier2_indices = [idx for idx in range(len(self.materials)) if idx not in tier1_seen]
        new_order = tier1_indices + tier2_indices
        self._tier1_count = len(tier1_indices)

        if new_order == list(range(len(self.materials))):
            return

        self.materials = [self.materials[idx] for idx in new_order]
        if len(self._material_rounds) == len(new_order):
            self._material_rounds = [self._material_rounds[idx] for idx in new_order]

        old_to_new_1based = {old_idx + 1: new_pos + 1 for new_pos, old_idx in enumerate(new_order)}
        remapped: list[PointVerdict] = []
        for verdict in self.coverage:
            if not verdict.evidence_ids:
                remapped.append(verdict)
                continue
            new_orders = sorted(
                {
                    old_to_new_1based[int(eid[1:])]
                    for eid in verdict.evidence_ids
                    if eid.startswith("E")
                    and eid[1:].isdigit()
                    and int(eid[1:]) in old_to_new_1based
                }
            )
            remapped.append(
                PointVerdict(
                    point_id=verdict.point_id,
                    status=verdict.status,
                    evidence_ids=tuple(evidence_id(order) for order in new_orders),
                    extracted_fact=verdict.extracted_fact,
                )
            )
        self.coverage = remapped

    def _fresh(self, queries: Sequence[PlanQuery]) -> list[PlanQuery]:
        """去掉已经跑过的查询（首轮 + 已发生的补证），一条都不重跑。"""

        done = {_normalize(item.query) for item in self.queries}
        return [item for item in queries if _normalize(item.query) not in done]

    # ── ⑥ 最终回答位（#149）──

    async def _finalize(self) -> None:
        """最终回答：只用最终材料池生成引用块，任一硬校验或缺口闸不过就 ``answer = None``。

        五件事按顺序做，顺序不能换：

        1. **没有材料就不问模型**（问了也只能编）：``answer = None``、``evidence_state``
           是 ``missing``——「根本没有材料」与「材料不足」在结构上要能分开。这时**不生成
           答案也就是最彻底的声明**：缺口由 ``coverage.gaps`` 逐要点交回，比在渲染串里追加
           一句没有块支撑的话诚实；
        2. **问强模型**（未配置 / 失败 / 超时换快模型兜底一次，标记进元数据）；
        3. **过四条硬校验**（:func:`finalize_answer`）：任何一块不过，整份答案作废，
           材料与计划照给——这是 ADR-0026 §3 的默认落点，不是一次失败；
        4. **过缺口闸**（票 #164）：判定说某个要点在材料里没有直接支撑时，答案里必须有
           一句「材料不足」——没有就是用自己的知识把缺口补上了，整份作废；
        5. **渲染串与块一起收下**：``answer`` 永远是块的渲染串，没有第二种来源。

        缺口要点（``self._gap_verdicts()``）在生成前就点名进提示词：指令与校验必须成对，
        只有校验没有指令等于让人猜一条不写在纸上的规矩。
        """

        if not self.materials:
            self.evidence_state = COMPLETENESS_MISSING
            return

        uncovered = self._uncovered_texts()
        prompt = build_finalizer_prompt(
            query=self.query,
            materials=self.materials,
            uncovered=uncovered,
            priority_count=self._tier1_count,
        )
        try:
            result = await self._answer_blocks(prompt, uncovered=uncovered)
        except AnswerRejected as exc:
            # 四条硬校验或缺口闸之一：**模型答了，但结论不能发**。整单不生成——
            # 材料、计划与缺口清单仍然完整交回（这一步不是模型调用失败）。
            self.answer_rejected_reason = exc.reason
            logger.warning(
                "research answer rejected",
                tenant=tenant_fingerprint(self.tenant_id),
                stage="finalize",
                reason=exc.reason,
            )
            return
        except Exception as exc:  # noqa: BLE001 - 模型调用失败：整单 50003，客户重试
            upstream = extract_upstream_error(exc)
            logger.warning(
                "research model call failed",
                tenant=tenant_fingerprint(self.tenant_id),
                stage="finalize",
                error=type(exc).__name__,
                **(upstream.log_fields() if upstream is not None else {}),
            )
            raise AppError(
                ErrorCode.MODEL_CALL_FAILED,
                data=upstream_error_data(upstream) if upstream is not None else None,
            ) from exc

        self._accept(result)

    def _accept(self, result: FinalAnswer) -> None:
        """把校验过的答案收下：答案是渲染串，块是它唯一的来源。"""

        self.answer = result.answer
        self.evidence_state = result.evidence_state
        self.citations = tuple(
            {
                "text": citation.text,
                "evidence_ids": list(citation.evidence_ids),
                "status": citation.status,
            }
            for citation in result.citations
        )

    def _uncovered_texts(self) -> list[str]:
        """缺口的要点正文（按要点顺序）：提示词点名与缺口闸共用这一份。

        只取 ``none`` 的要点——``unknown`` 不进去：材料到了但没再审过的要点不该被当成缺口
        点名，否则模型会为一块其实有材料的要点写「材料不足」。
        """

        texts = {point.point_id: point.text for point in self.points}
        return [texts[point_id] for point_id in self._gap_verdicts()]

    async def _answer_blocks(self, prompt: str, *, uncovered: Sequence[str]) -> FinalAnswer:
        """问一次生成：单一 ``default`` 角色，失败由 ``_finalize`` 翻成整单 50003。

        第 13 步删掉了「强模型 + 快模型兜底」两条路径：平台不再分强弱模型，模型调用
        失败也不再静默降级（客户重试即可）。硬校验不过（``AnswerRejected``）不是模型
        失败——它是「答了但不能发」，仍按既有规矩返回 ``answer = null`` + 材料。
        """

        return await self._ask_once(await self.llm_factory(), prompt, uncovered=uncovered)

    async def _ask_once(
        self, provider: Any, prompt: str, *, uncovered: Sequence[str]
    ) -> FinalAnswer:
        """一次生成尝试：**先计数再发**（已经发出的调用就算失败也计成本），带单次硬超时。

        超时只在这里发生（见 ``research_limits`` 的模块文档）：生成是最后一步，后面没有
        下一个阶段能替它收尾，所以只有这一处「强制中断」是划算的。
        """

        self.model_calls += 1
        raw = await asyncio.wait_for(
            provider.chat_structured(AnswerOut, system=FINALIZER_SYSTEM, user=prompt),
            timeout=FINALIZER_TIMEOUT_SECONDS,
        )
        return finalize_answer(raw, materials=self.materials, uncovered=uncovered)

    # ── 阶段间检查 ──

    def _budget_stop(self) -> StopReason | None:
        """进入新阶段前的唯一闸门：先看时间，再看模型调用次数。

        顺序固定（时间优先）：两个都越界时，报「慢」比报「调用次数多」更贴近调用方的
        感受，而且 ``timeout`` 还能解释「为什么这次明明没到 4 次调用也停了」。
        """

        if self._elapsed() >= self.limits.stage_budget_seconds:
            return StopReason.TIMEOUT
        if self.model_calls >= self.limits.max_model_calls:
            return StopReason.BUDGET_EXHAUSTED
        return None

    def _elapsed(self) -> float:
        return self.clock() - self._started

    # ── 模型调用与收尾 ──

    async def _call(self, schema: type[BaseModel], system: str, user: str) -> Any:
        """一次结构化调用；**先计数再发**——已经发出的调用就算失败也计成本。"""

        if self._provider is None:
            self._provider = await self.llm_factory()
        self.model_calls += 1
        return await self._provider.chat_structured(schema, system=system, user=user)

    def _coverage_for_outcome(self) -> tuple[PointVerdict, ...]:
        """交回给调用方的逐要点判定：判过就是判定本身，**没判过就全是 unknown**。

        「没判过」有几种来历（规划失败、阶段预算在判定之前用尽、判定失败），它们对一个
        调用方来说是同一件事：这次没有人看过「哪个要点有支撑」。这时候给 ``none`` 会凭空造
        缺口，给 ``supported`` 会假装有支撑，所以只有 ``unknown`` 是诚实的。
        """

        if self._judged:
            return tuple(self.coverage)
        return tuple(
            PointVerdict(point_id=point.point_id, status=SUPPORT_UNKNOWN) for point in self.points
        )

    def _outcome(self, reason: StopReason) -> ResearchOutcome:
        coverage = self._coverage_for_outcome()
        outcome = ResearchOutcome(
            points=tuple(self.points),
            queries=tuple(self.queries),
            materials=tuple(self.materials),
            searches=self.searches,
            followup_rounds=self.followup_rounds,
            model_calls=self.model_calls,
            duration_ms=int(self._elapsed() * 1000),
            stop_reason=reason,
            answer=self.answer,
            citations=self.citations,
            evidence_state=self.evidence_state,
            sub_search_degraded=_dedupe(self._sub_search_degraded),
            answer_rejected_reason=self.answer_rejected_reason,
            coverage=coverage,
        )
        # 响应与日志**同一套词**（六种停止原因「响应 / 日志 / 界面同一套词」）。
        # 日志只放派生量与计数，绝不放原问题、查询原文或模型写的文本；拒绝原因是一个
        # 固定串（一因一码），所以它可以进日志。缺口只记条数：要点文本是模型写的，
        # 它不该进日志（那是一条可能夹带正文的通道）。
        logger.info(
            "research finished",
            tenant=tenant_fingerprint(self.tenant_id),
            stop_reason=reason.value,
            model_calls=self.model_calls,
            searches=self.searches,
            followup_rounds=self.followup_rounds,
            points=len(self.points),
            materials=len(self.materials),
            duration_ms=outcome.duration_ms,
            evidence_state=outcome.evidence_state,
            coverage_gaps=len(outcome.gaps),
            answered=outcome.answer is not None,
            answer_rejected=self.answer_rejected_reason,
            sub_search_degraded=list(outcome.sub_search_degraded),
        )
        return outcome


def _dedupe(reasons: Sequence[str]) -> tuple[str, ...]:
    """去重保序：同一个原因出现两次不给任何信息，只会让那一栏随子查询条数膨胀。

    空串丢弃：注入的检索实现不该回一条空串，但「回了一条空串」不该变成响应里的一格空白
    ——那一栏的读者是拿它做统计的。
    """

    seen: dict[str, None] = {}
    for reason in reasons:
        if isinstance(reason, str) and reason.strip():
            seen.setdefault(reason, None)
    return tuple(seen)


async def run_research(
    *,
    query: str,
    tenant_id: str,
    search: SearchCallable,
    llm_factory: LLMFactory | None = None,
    sub_search_degraded: Sequence[str] = (),
    clock: Clock | None = None,
    limits: ResearchLimits | None = None,
    kb_context: str | None = None,
) -> ResearchOutcome:
    """跑一次「规划 → 并行检索 → 覆盖判定 → 定向补证 → 生成引用块」。

    ``search`` 是**注入的检索内核**（一次子查询一次调用）；``llm_factory`` 是规划 / 覆盖
    判定 / 复查 / 生成四阶段共用的模型工厂（第 13 步起只有一个 ``default`` 角色）；
    ``clock`` 是可推进的单调时钟（缺省 ``time.monotonic``，用例用它把阶段预算推到 90 秒
    之外而不用真的等）。这些都是父 spec #138 定下的接缝，本函数不自己去造任何一个。

    ``sub_search_degraded`` 是**检索实现自己交上来的原因**（内核每降级一条记一条）：它必须
    从检索那一层带过来，因为「查的时候降级了」在材料里看不出来——而它又不能让子检索各写
    一行归属索引（ADR-0028）。于是外层收成一个列表递进来，这里只负责去重与上交。
    """

    run = _Run(
        query=query,
        tenant_id=tenant_id,
        search=search,
        llm_factory=llm_factory,
        sub_search_degraded=sub_search_degraded,
        clock=clock or time.monotonic,
        limits=limits,
        kb_context=kb_context,
    )
    return await run.execute()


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


async def _noop_controlled_search(_query: str) -> list[dict[str, Any]]:
    return []


async def judge_controlled_pool(
    *,
    query: str,
    tenant_id: str,
    points: Sequence[PlanPoint],
    materials: Sequence[Mapping[str, Any]],
    llm_factory: LLMFactory | None = None,
    limits: ResearchLimits | None = None,
) -> ControlledJudgeResult:
    """在静态受控材料池上执行一次生产路径覆盖判定（复用同一套提示词、校验与缺口推导）。"""

    run = _Run(
        query=query,
        tenant_id=tenant_id,
        search=_noop_controlled_search,
        llm_factory=llm_factory,
        sub_search_degraded=(),
        clock=time.monotonic,
        limits=limits or DEFAULT_RESEARCH_LIMITS,
    )
    run.points = list(points)
    run.materials = [dict(row) for row in materials]
    verdicts, proposed = await run._judge()
    return ControlledJudgeResult(
        verdicts=tuple(verdicts),
        gaps=_gap_point_ids(verdicts),
        proposed_queries=tuple(proposed),
        model_calls=run.model_calls,
    )


async def finalize_controlled_pool(
    *,
    query: str,
    tenant_id: str,
    points: Sequence[PlanPoint],
    materials: Sequence[Mapping[str, Any]],
    coverage: Sequence[PointVerdict],
    llm_factory: LLMFactory | None = None,
    limits: ResearchLimits | None = None,
) -> ControlledFinalizeResult:
    """在静态受控材料池与给定覆盖判定上执行一次生产路径引用块合成与缺口闸校验。"""

    run = _Run(
        query=query,
        tenant_id=tenant_id,
        search=_noop_controlled_search,
        llm_factory=llm_factory,
        sub_search_degraded=(),
        clock=time.monotonic,
        limits=limits or DEFAULT_RESEARCH_LIMITS,
    )
    run.points = list(points)
    run.materials = [dict(row) for row in materials]
    run.coverage = list(coverage)
    run._judged = True
    await run._finalize()
    return ControlledFinalizeResult(
        answer=run.answer,
        citations=run.citations,
        evidence_state=run.evidence_state,
        answer_rejected_reason=run.answer_rejected_reason,
        model_calls=run.model_calls,
    )


__all__ = [
    "ControlledFinalizeResult",
    "ControlledJudgeResult",
    "CoverageJudgement",
    "MAX_DECIDER_ITEM_CHARS",
    "MAX_DECIDER_MATERIAL_CHARS",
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
    "SUPPORT_NONE",
    "SUPPORT_SUPPORTED",
    "SUPPORT_UNKNOWN",
    "build_judge_prompt",
    "build_planner_prompt",
    "finalize_controlled_pool",
    "judge_controlled_pool",
    "material_key",
    "run_research",
]
