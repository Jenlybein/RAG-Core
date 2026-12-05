"""独立极简查询分解器（`/rag/decompose`，#246）。

与受控 Research 的 ``ResearchPlan`` / ``_PLANNER_SYSTEM`` 彻底解耦：
- Research 是多轮状态机，需要 ``points`` 与补证覆盖判定；
- ``/rag/decompose`` 是单轮一次性端点，只需要判断「单问题直查（``direct``）还是
  复合问题正交拆解（``decompose``）」并产出 2~``max_sub_queries`` 条自包含短句。

四条约定：
1. **意图判定先于计划校验**：``no_content`` 立刻抛出 ``20033``，绝不被误判成
   ``50003``；模型超时、网络异常、非法结构一律抛出 ``50003``，绝不静默降级。
2. **保守直查门禁**：单事实、单概念、单参数、单错误码或单流程一律走 ``direct``，
   绝不为凑数同义改写。
3. **收敛不足自动折叠**：空白规范化、过滤空串、保序去重并按 ``max_sub_queries``
   截断后，若仅剩 ``<= 1`` 条子查询，自动折叠回 ``action="direct"``、`sub_queries=()`。
4. **通用无语料泄露**：系统提示词不包含任何特定文档名、产品型号或错误码特例；
   中性 ``kb_context`` 仅作领域语境参考，禁止机械复制大类泛词。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import structlog
from pydantic import BaseModel, Field, field_validator

from app.core.config import settings
from app.core.exceptions import AppError, ErrorCode
from app.providers.upstream_errors import extract_upstream_error, upstream_error_data
from app.services.query_intent import (
    INTENT_NO_CONTENT,
    INTENT_SEARCH,
    QueryIntent,
    ensure_search_intent,
)
from app.services.retrieval_options import DECOMPOSE_MAX_SUB_QUERIES_DEFAULT

logger = structlog.get_logger(__name__)

#: 分解动作：``direct`` 表示单问题直查快路径，``decompose`` 表示拆为多条并行子查询。
DecomposeAction = Literal["direct", "decompose"]
ACTION_DIRECT: DecomposeAction = "direct"
ACTION_DECOMPOSE: DecomposeAction = "decompose"

#: 注入的模型工厂（测试替身接缝；缺省走单一 ``default`` 角色）。
LLMFactory = Callable[[], Awaitable[Any]]

# 通用无语料泄露系统提示词：四条通用规则，严禁出现特定语料中的产品型号、文档名或错误码。
_SYSTEM_PROMPT = (
    "你是检索查询分解器：根据用户提问与可选知识库范围，判断是否需要把复合问题拆成多条独立子查询，供并行文档检索使用。\n"
    "1. 先判意图（intent）：\n"
    "- 若输入没有任何想查的内容（仅标点、符号、感叹词、复读字符或纯情绪发泄而无具体信息需求），"
    '设 intent="no_content"、action="direct"、sub_queries=[]、rewritten_query=null，并在 reason 中用一句话简述原因。\n'
    '- 只要包含具体信息需求，设 intent="search"，且 reason 必须为 null（不得输出任何解释文本）。\n'
    '2. 保守直查门禁与单句可选去噪（action 与 rewritten_query，仅 intent="search" 时）：\n'
    "- 同一主题、同一实体或同一政策/规则/故障下的单点查询或紧邻关联追问（例如同一规则的时限与费用/例外条件、"
    "同一产品的相邻规格参数、同一故障的根因与处置步骤，即使包含多个问句、较长工单背景、口语铺垫或同一故障的多个伴随现象，"
    '只要在文档中通常归属同一主题或同一章节），一律优先设 action="direct"、sub_queries=[]，'
    "严禁把同一主题的紧邻子问拆碎成多条高度重叠的子查询，也严禁为了凑数按「原因/影响/处置」硬拆。\n"
    "- ⚠️ 噪声背景工单/纪要强直查规则：若输入是包含大量与真正提问无关的寒暄吐槽、聊天记录、跨部门工单或早会纪要"
    "（例如前文罗列「刚处理完 / 正在迁 / 核对完毕 / 还在吵 / 一是…二是…三是…」等已完成或已提及的无关背景事件，"
    "仅在末尾或局部通过「顺带问一句 / 最后帮问 / 真正想查的是……」提出单一核心问题），"
    '必须设 action="direct"、sub_queries=[]，并在 rewritten_query 中彻底剥离所有无关背景事件、只提炼真正待查的那一个核心问句（10~25 字）；'
    "严禁把已完成或无关的背景事件误拆成多条并列子查询！\n"
    "- 单纯询问两个概念、模式或规则之间的区别、差异、对比或兼容/共用关系（文档中往往位于同一篇综合对比节）时，"
    '优先设 action="direct"（必要时在 rewritten_query 中给出一句精炼对比短句）；若原句同时包含其他独立子问题需拆解，'
    "则保留一条同时包含两者的联合对比子查询，严禁拆碎成两条孤立的单概念查询。\n"
    '- 仅当 action="direct" 且原句存在明显口语、行业黑话/研发缩写、长工单背景噪音或紧邻双问需凝练时，'
    "在 rewritten_query 中提炼一条 10~25 字的规范书面中文检索短句（去噪场景只保留核心发问目标，剔除无关背景；"
    "非去噪场景完整保留原句实体、编号、错误码、版本与现行/例外等限定条件）；"
    "若原句本身已经清晰、简洁、精确，rewritten_query 必须为 null。\n"
    "- 仅当原句**真正同时发问**并明确跨越至少 2 个彼此独立的目标主体/产品/版本、同时排查至少 2 个独立报错/告警、"
    '或明确需要跨至少 2 个不同文档域的独立政策/流程环节串联核对时，才设 action="decompose" 且 rewritten_query=null。\n'
    '3. 最小正交拆解规范（仅 action="decompose" 时）：\n'
    "- 横向对比 3 个及以上独立实体（型号、版本、方案、地区等）的多维参数时，必须按实体或版本维度拆分"
    "（每条子查询聚焦 1 个目标实体及其待对比指标），严禁按属性维度拆分并把多个实体打包塞进同一条子查询；"
    "若待对比实体数超过 max_sub_queries，可将最相近实体两两成组。\n"
    "- 前后关联或条件触发型提问（例如先提及某事件/故障/条款前提，再顺着其关联决议或另一项规范追问若干细则）时，"
    "严禁把前半句的前置事件、告警编号或前提条款当作噪音丢弃，也严禁把后半句同一规范内的多条细节碎拆成 3~4 条查询；"
    "应保留 1 条定位前置事件或前提依据的子查询，并将后半句同一目标规范下的多个追问合并为 1 条高信噪比子查询。\n"
    "- 严格按原句实际涉及的独立实体或独立文档域数量最小化拆解（2 至 max_sub_queries 条，宁少勿多）："
    "同一目标文档或同一政策模块内的多个问点应合并在同 1 条子查询内，严禁拆出高度重叠的冗余子查询挤占召回名额。\n"
    "- 每条子查询为 10~25 字的规范书面中文检索短句，"
    "聚焦 3~5 个核心实词，避免堆砌同义词或冗长背景（以匹配关键词检索的最小词项命中门槛）。\n"
    "- 只做检索拆解，不回答问题、不解释、不编造用户未提供的信息。\n"
    "4. 实体补全与指代消解：\n"
    "- 每条子查询必须完全自包含，严禁出现「它」「其」「前者」「后者」「两者」「分别」「各自」「上述」等指代词；"
    "必须将原句中共享的目标主体、产品/型号、版本号、事故/项目编号、错误码、时间/数值或现行/例外等限定条件完整重复到**每一条**相关子查询中"
    "（严禁在后续子查询中省略版本号或主体名导致误召回旧版本文档）。\n"
    "- 若多个技术参数均隶属于同一个明确版本号或同一篇部署/发布文档，优先合在同 1 条子查询或直接走 direct，避免强拆丢失版本锚点。\n"
    "- 知识库名称与描述仅作领域语境参考，切勿将其中的泛化大类词机械复制到子查询中。"
)


class DecomposePlan(BaseModel):
    """独立查询分解器的极简结构化输出。"""

    intent: QueryIntent = INTENT_SEARCH
    action: DecomposeAction = ACTION_DIRECT
    sub_queries: list[str] = Field(default_factory=list)
    rewritten_query: str | None = None
    reason: str | None = None

    @field_validator("intent", mode="before")
    @classmethod
    def _unknown_intent_means_search(cls, value: Any) -> QueryIntent:
        if isinstance(value, str) and value.strip().lower() == INTENT_NO_CONTENT:
            return INTENT_NO_CONTENT
        return INTENT_SEARCH

    @field_validator("action", mode="before")
    @classmethod
    def _unknown_action_means_direct(cls, value: Any) -> DecomposeAction:
        if isinstance(value, str) and value.strip().lower() == ACTION_DECOMPOSE:
            return ACTION_DECOMPOSE
        return ACTION_DIRECT

    @field_validator("sub_queries", mode="before")
    @classmethod
    def _none_sub_queries_means_empty(cls, value: Any) -> Any:
        return [] if value is None else value


@dataclass(frozen=True)
class DecomposeOutcome:
    """一次查询分解的成功结果。

    ``action == "direct"`` 时 ``sub_queries`` 恒为空元组 ``()``，可携带去噪后的可选
    ``rewritten_query``；``action == "decompose"`` 时 ``sub_queries`` 至少含 2 条去重后的
    非空短句且 ``rewritten_query`` 恒为 ``None``。
    """

    action: DecomposeAction
    sub_queries: tuple[str, ...]
    duration_ms: float
    rewritten_query: str | None = None


async def _default_llm_factory() -> Any:
    from app.providers.llm import get_llm_provider

    return await get_llm_provider("scene:query_decompose")


def _build_user_prompt(
    *,
    query: str,
    max_sub_queries: int,
    kb_context: str | None = None,
) -> str:
    lines = [
        f"用户提问：{query}",
        f"最多拆解子查询数（max_sub_queries）：{max_sub_queries}",
    ]
    if kb_context:
        lines.append(f"知识库范围：{kb_context}")
    lines.append("请按规则判定意图与是否需要拆解，并输出结构化结果。")
    return "\n".join(lines)


def _extract_raw_intent(raw: Any) -> tuple[str | None, str | None]:
    """在计划形状校验之前先读 ``intent`` 与 ``reason``，避免 ``no_content`` 被翻成 ``50003``。"""

    if isinstance(raw, DecomposePlan):
        return raw.intent.strip().lower(), raw.reason
    payload: Mapping[str, Any] | None = (
        raw.model_dump()
        if isinstance(raw, BaseModel)
        else (raw if isinstance(raw, Mapping) else None)
    )
    if payload is None:
        return None, None
    intent = payload.get("intent")
    reason = payload.get("reason")
    return (
        intent.strip().lower() if isinstance(intent, str) else None,
        reason if isinstance(reason, str) else None,
    )


def _coerce_plan(raw: Any) -> DecomposePlan:
    if isinstance(raw, DecomposePlan):
        return raw
    if isinstance(raw, BaseModel):
        return DecomposePlan.model_validate(raw.model_dump())
    if isinstance(raw, dict):
        return DecomposePlan.model_validate(raw)
    raise ValueError(f"查询分解返回了不认识的形状：{type(raw).__name__}")


def _normalize_text(text: str) -> str:
    return " ".join(text.split())


def _normalize_rewritten_query(
    candidate: str | None,
    *,
    original_query: str,
) -> str | None:
    if not isinstance(candidate, str):
        return None
    normalized = _normalize_text(candidate)
    if not normalized or normalized == _normalize_text(original_query):
        return None
    return normalized


def _normalize_sub_queries(raw_queries: Sequence[str], *, max_sub_queries: int) -> tuple[str, ...]:
    limit = max(1, max_sub_queries)
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw_queries:
        normalized = _normalize_text(item)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(normalized)
        if len(cleaned) >= limit:
            break
    return tuple(cleaned)


async def plan_decompose(
    *,
    query: str,
    max_sub_queries: int = DECOMPOSE_MAX_SUB_QUERIES_DEFAULT,
    kb_context: str | None = None,
    timeout_ms: int | None = None,
    llm_factory: LLMFactory | None = None,
) -> DecomposeOutcome:
    """规划一次查询分解：返回 ``direct`` 或 ``decompose`` 及其收敛后的子查询元组。

    * ``intent == "no_content"`` → ``AppError(ErrorCode.QUERY_HAS_NO_CONTENT)``（``20033``）；
    * 超时 / 模型抛错 / 非法结构 → ``AppError(ErrorCode.MODEL_CALL_FAILED)``（``50003``）。
    """

    factory = llm_factory or _default_llm_factory
    effective_timeout_s = (
        timeout_ms if timeout_ms is not None else settings.DECOMPOSE_TIMEOUT_MS
    ) / 1000.0
    started = time.perf_counter()

    try:
        provider = await factory()
        raw = await asyncio.wait_for(
            provider.chat_structured(
                DecomposePlan,
                system=_SYSTEM_PROMPT,
                user=_build_user_prompt(
                    query=query,
                    max_sub_queries=max_sub_queries,
                    kb_context=kb_context,
                ),
            ),
            timeout=effective_timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 统一翻成可重试的业务失败
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        upstream = extract_upstream_error(exc)
        logger.warning(
            "decompose planner model call failed",
            duration_ms=duration_ms,
            error=type(exc).__name__,
            **(upstream.log_fields() if upstream is not None else {}),
        )
        raise AppError(
            ErrorCode.MODEL_CALL_FAILED,
            data=upstream_error_data(upstream) if upstream is not None else None,
        ) from exc

    duration_ms = round((time.perf_counter() - started) * 1000, 2)

    # 意图判定先于计划形状校验，且位于两段 try 之间，防止 20033 被误翻成 50003。
    raw_intent, raw_reason = _extract_raw_intent(raw)
    ensure_search_intent(intent=raw_intent, reason=raw_reason)

    try:
        plan = _coerce_plan(raw)
    except Exception as exc:  # noqa: BLE001 - 形状不合法 = 本次模型回答不可用
        logger.warning(
            "decompose plan output rejected",
            duration_ms=duration_ms,
            error=type(exc).__name__,
        )
        raise AppError(ErrorCode.MODEL_CALL_FAILED) from exc

    # 纵深防御：模型校验规范化后再复核一次意图，杜绝任何 no_content 绕过。
    ensure_search_intent(intent=plan.intent, reason=plan.reason)

    if plan.action == ACTION_DIRECT:
        rewritten = _normalize_rewritten_query(plan.rewritten_query, original_query=query)
        logger.info(
            "decompose planned direct",
            duration_ms=duration_ms,
            has_rewritten_query=rewritten is not None,
        )
        return DecomposeOutcome(
            action=ACTION_DIRECT,
            sub_queries=(),
            duration_ms=duration_ms,
            rewritten_query=rewritten,
        )

    cleaned = _normalize_sub_queries(plan.sub_queries, max_sub_queries=max_sub_queries)
    if len(cleaned) <= 1:
        folded_candidate = cleaned[0] if len(cleaned) == 1 else plan.rewritten_query
        rewritten = _normalize_rewritten_query(folded_candidate, original_query=query)
        if rewritten is None and len(cleaned) == 1:
            rewritten = _normalize_rewritten_query(plan.rewritten_query, original_query=query)
        logger.info(
            "decompose folded to direct",
            duration_ms=duration_ms,
            unique_sub_queries=len(cleaned),
            has_rewritten_query=rewritten is not None,
        )
        return DecomposeOutcome(
            action=ACTION_DIRECT,
            sub_queries=(),
            duration_ms=duration_ms,
            rewritten_query=rewritten,
        )

    logger.info(
        "decompose planned multi-query",
        duration_ms=duration_ms,
        sub_query_count=len(cleaned),
    )
    return DecomposeOutcome(
        action=ACTION_DECOMPOSE,
        sub_queries=cleaned,
        duration_ms=duration_ms,
        rewritten_query=None,
    )


__all__ = [
    "ACTION_DECOMPOSE",
    "ACTION_DIRECT",
    "DecomposeAction",
    "DecomposeOutcome",
    "DecomposePlan",
    "LLMFactory",
    "plan_decompose",
]
