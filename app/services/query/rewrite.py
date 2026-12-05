"""查询改写：把用户那句口语问法改写成文档表述。

第 13 步起 `/rag/rewrite` 是一条**独立端点**：调用方选它就是要花这一次大模型调用，
所以「意图/去留判定 + 单句改写」这条加工链只在这里发生，`/rag/retrieve` 恒等原句直查。

四条约定：

1. **只做改写，不做问答**：提示词明确「不回答、不解释、不扩展、不编造」，并在需要改写时要求一条
   10~25 字的规范书面中文短句。改写错了只是召回得不好；让模型顺手答一句，检索就会拿一段
   编造的内容去查库。
2. **失败即整单失败**：超时 / 抛错 / 空返回 / 空串 / 结构不合法一律抛
   ``AppError(ErrorCode.MODEL_CALL_FAILED)``（50003，客户重试），绝不静默回退成
   「原句直查」的伪装结果。旧串 ``query rewrite failed`` 就此退役。
3. **不吞取消信号**：``except Exception`` 只兜业务失败，``CancelledError`` /
   ``SystemExit`` 这类 ``BaseException`` 继续上抛。
4. **单一 ``default`` 模型角色**：与分解、Research 四阶段共用同一套接入，
   温度在 Provider 里固定为 0，所以同样的请求两次改写结果一致。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Literal

import structlog
from pydantic import BaseModel, field_validator

from app.core.config import settings
from app.core.exceptions import AppError, ErrorCode
from app.providers.upstream_errors import extract_upstream_error, upstream_error_data
from app.services.query_intent import (
    INTENT_NO_CONTENT,
    INTENT_SEARCH,
    QueryIntent,
    ensure_search_intent,
)

logger = structlog.get_logger(__name__)

#: 改写三态策略：``keep`` 原句直通单句快路径，``expand`` 扩展并集（原句 + 改写句），
#: ``denoise`` 去噪替换（剔除无关噪音与被否定/排除实体后以改写句主导召回与重排）。
RewriteAction = Literal["keep", "expand", "denoise"]
ACTION_KEEP: RewriteAction = "keep"
ACTION_EXPAND: RewriteAction = "expand"
ACTION_DENOISE: RewriteAction = "denoise"
#: 向后兼容别名（旧二态 ``rewrite`` 语义现归口到 ``expand``）。
ACTION_REWRITE: RewriteAction = ACTION_EXPAND

# 通用无语料泄露系统提示词：只描述意图判定、三态策略（keep / expand / denoise）与通用语言
# 改写规范，绝不写入任何特定语料的文档名、产品型号、专有错误码或术语对照表；绝不给模型答题角色，
# 避免把编造答案写进检索句。
_SYSTEM_PROMPT = (
    "你是检索查询改写器：根据用户提问与可选知识库范围，做一次极简单句意图判定、三态改写策略判定与书面短句改写。\n"
    "1. 先判意图（intent）：\n"
    "- 若输入没有任何想查的内容（仅标点、符号、感叹词、复读字符或纯情绪发泄而无具体信息需求），"
    '设 intent="no_content"、action="keep"、query=""，并在 reason 中简述原因。\n'
    '- 只要包含具体信息需求，设 intent="search"，且 reason 必须为 null（不得输出任何解释文本）。\n'
    '2. 再判三态策略（action，仅 intent="search" 时）：\n'
    "- keep：若原句已经清晰、简洁、精确（明确指向特定对象、专有名词、型号、编号、版本、错误码或参数，"
    "且无明显口语废话、噪音背景或否定排除干扰；包括包含多个明确技术问点或约束条件的规范长问句），"
    '设 action="keep"，query 原样保留原句。\n'
    "- expand：若原句为口语化表达、纯现象描述、俗称或中英混写/研发缩写，且不含误导性长背景噪音或显式否定/排除实体，"
    '需要规范化或补充通用书面检索术语以便与原句并集召回时，设 action="expand"。\n'
    '- denoise：仅当原句包含以下任一**明确会污染召回与重排**的情形时，才设 action="denoise"：\n'
    "  (a) 显式否定、排除或反向划界约束（如「不要看 X / 不是 Y / 排除 Z / 别查旧版只看新版」等），"
    "原句里的被排除对象会把无关干扰文档顶进前排；\n"
    "  (b) 含有大量与真正提问无关的寒暄吐槽、聊天记录、工单/会议纪要背景叙述"
    "（例如前文罗列「刚处理完 / 正在迁 / 核对完毕 / 还在吵」等已完成或无关事件，仅在末尾或某一句通过「顺带问一句 / 最后帮问 / 真正想查的是……」提出单一核心问题）。\n"
    "  ⚠️ 注意区分：若多个子主题**都在真正发问**（并列复合问句），应选 keep 或 expand 并保留全部发问子主题；"
    '一旦判定为 action="denoise"，则**必须彻底删除**无关背景事件与被排除实体，绝不可把背景噪音压缩成多段分号关键词塞进改写句。\n'
    '3. 改写规范（仅 action="expand" 或 action="denoise" 时）：\n'
    "- 产出一条精炼规范的书面中文检索短句（单要点或去噪后核心问句严格控制在 10~25 字；多要点并列发问的 expand 可放宽至 40 字），避免堆砌冗长同义词。\n"
    '- action="expand" 时：将口语现象、俗称或中英缩写转为规范书面工程/业务检索术语，'
    "完整保留原句的全部关键实体、发问子主题、型号、版本、编号、错误码与时间/数值范围等限定条件。\n"
    '- action="denoise" 时：彻底剔除无关背景事件（已处理完/无关工单/早会流水账）、寒暄吐槽以及所有被明确否定或排除的实体/对象，'
    "只保留真正待检索的那一个核心提问目标与必要约束（严禁把无关背景总结成关键词串，严禁出现被否定或排除的对象）。\n"
    "- 知识库名称与描述仅作领域语境参考，切勿将其中的泛化大类词机械拼接到改写句中。\n"
    "- 只做改写，不回答用户的问题、不解释、不扩展无关话题、不编造用户未提供的信息。"
)


class QueryRewrite(BaseModel):
    """结构化输出的形状：意图判定 + 三态动作判定 + 极简书面短句 + 拒识理由。

    用 schema 而不是自由文本，是为了让「模型说了什么」有可校验的形状——各家在结构化
    输出上的差异由大模型层消化。``expand`` / ``denoise`` 产出的空串由本模块判为失败
    （那是「模型什么都没改出来」，不是「用户问了个空问题」）。

    ``intent`` 缺省 ``search``、``action`` 缺省 ``expand``：模型没给、给了历史取值
    ``rewrite`` 或给了不认识的值，一律宽容回落为 ``expand`` 而不触发结构校验失败（50003）。
    ``reason`` 仅在 ``intent="no_content"`` 时由模型填写并进日志/错误提示，正常检索意图
    要求为 ``null`` 以节省输出 token。
    """

    intent: QueryIntent = INTENT_SEARCH
    action: RewriteAction = ACTION_EXPAND
    query: str = ""
    reason: str | None = None

    @field_validator("query", mode="before")
    @classmethod
    def _none_query_means_empty(cls, value: Any) -> Any:
        """``keep`` / ``no_content`` 时模型可能省略 ``query`` 或回 ``null``，归一为空串再交下游判定。"""

        return "" if value is None else value

    @field_validator("intent", mode="before")
    @classmethod
    def _unknown_intent_means_search(cls, value: Any) -> QueryIntent:
        """不认识的取值一律当成 ``search``。

        ``Literal`` 直接校验会把「模型回了 ``no-intent`` 这种词」变成一个结构错误，
        于是整单变成 ``50003``（客户重试也修不好）。判定字段的正确失败方式是**放行**：
        它只是优化，不是安全边界。
        """

        if isinstance(value, str) and value.strip().lower() == INTENT_NO_CONTENT:
            return INTENT_NO_CONTENT
        return INTENT_SEARCH

    @field_validator("action", mode="before")
    @classmethod
    def _unknown_action_means_expand(cls, value: Any) -> RewriteAction:
        """兼容三态与历史取值：``keep`` / ``denoise`` 原样识别，历史 ``rewrite`` 或未知值宽容回落 ``expand``。"""

        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized == ACTION_KEEP:
                return ACTION_KEEP
            if normalized == ACTION_DENOISE:
                return ACTION_DENOISE
        return ACTION_EXPAND


@dataclass(frozen=True)
class RewriteOutcome:
    """一次改写的**成功**结果：最终用哪句、耗时、归一化后的动作（``keep`` / ``expand`` / ``denoise``）。

    失败不产出一个 outcome——它抛 ``50003``。所以这里没有 ``reason`` / ``applied``
    这类「其实降级过」的字段：调用方拿到 outcome 就意味着改写判定真的完成了。
    """

    query: str
    duration_ms: float
    action: RewriteAction = ACTION_EXPAND


def _build_user_prompt(query: str, hint: str | None) -> str:
    """用户原话 + 可选的知识库名称 / 描述。"""

    lines = [f"用户原话：{query}"]
    if hint:
        lines.append(f"知识库：{hint}")
    lines.append("请按规则判定意图与改写策略（keep / expand / denoise），并输出结构化检索语句。")
    return "\n".join(lines)


def _is_ineffective_denoise(original: str, rewritten: str) -> bool:
    """判定 ``denoise`` 是否退化为「把无关背景压缩成多段分号关键词汤」的假去噪。

    真正的去噪会把冗长噪声工单或否定排除句压缩成单一精炼的核心问句；若改写结果仍塞满
    ``≥ 2`` 个分号且超长（> 45 字），或在长文本上几乎未缩减（> 60 字且占原句 ≥ 65%），
    说明模型没有剥离背景噪音——此时切回 ``expand`` 保留原句进入双路召回与重排，避免单路假去噪反杀原句。
    """

    semi_count = rewritten.count("；") + rewritten.count(";")
    if semi_count >= 2 and len(rewritten) > 45:
        return True
    orig_len = len(original.strip())
    return orig_len >= 80 and len(rewritten) > 60 and len(rewritten) >= int(orig_len * 0.65)


def _coerce(raw: Any) -> QueryRewrite:
    """把 ``LLMProvider`` 的返回值收敛成 schema 实例；不认识的形状直接抛错。"""

    if isinstance(raw, QueryRewrite):
        return raw
    if isinstance(raw, BaseModel):
        return QueryRewrite.model_validate(raw.model_dump())
    if isinstance(raw, dict):
        return QueryRewrite.model_validate(raw)
    raise ValueError(f"查询改写返回了不认识的形状：{type(raw).__name__}")


async def rewrite_query(
    *, query: str, hint: str | None = None, timeout_ms: int | None = None
) -> RewriteOutcome:
    """改写成文档表述；任何失败都抛 ``50003``（客户重试），绝不静默降级。

    ``timeout_ms`` 缺省读服务端配置。端点决定「要不要改写」，所以这里不再有
    ``enabled`` 开关——调用方不调它就等于不改写。
    """

    from app.providers.llm import get_llm_provider

    started = time.perf_counter()
    try:
        provider = await get_llm_provider("scene:query_rewrite")
        raw = await asyncio.wait_for(
            provider.chat_structured(
                QueryRewrite,
                system=_SYSTEM_PROMPT,
                user=_build_user_prompt(query, hint),
            ),
            timeout=(timeout_ms if timeout_ms is not None else settings.QUERY_REWRITE_TIMEOUT_MS)
            / 1000,
        )
        result = _coerce(raw)
    except Exception as exc:  # noqa: BLE001 - 统一翻成可重试的业务失败
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        upstream = extract_upstream_error(exc)
        logger.warning(
            "query rewrite model call failed",
            duration_ms=duration_ms,
            # 只记异常类型与脱敏归因，不记原文：异常文案可能夹带用户提问或提示词。
            error=type(exc).__name__,
            **(upstream.log_fields() if upstream is not None else {}),
        )
        raise AppError(
            ErrorCode.MODEL_CALL_FAILED,
            data=upstream_error_data(upstream) if upstream is not None else None,
        ) from exc

    duration_ms = round((time.perf_counter() - started) * 1000, 2)

    # 意图判定跟着**这一次**调用走：模型说「没有想查的东西」就停在这里，不降级成原句直查
    # （降级会让调用方以为改写真的发生了）。这一句必须在 try 之外：``20033`` 被包在
    # 那个 ``except Exception`` 里会被翻成 ``50003``，调用方就分不清「问题是垃圾」与
    # 「模型挂了」。
    ensure_search_intent(intent=result.intent, reason=result.reason)

    if result.action == ACTION_KEEP:
        logger.info("query rewrite kept", duration_ms=duration_ms, action=ACTION_KEEP)
        return RewriteOutcome(query=query, duration_ms=duration_ms, action=ACTION_KEEP)

    rewritten = result.query.strip()
    if not rewritten:
        logger.warning("query rewrite returned nothing", duration_ms=duration_ms)
        raise AppError(ErrorCode.MODEL_CALL_FAILED)

    # 改写产出与原句去首尾空白完全一致时，自动归一为 keep 快路径，避免重复召回与重排。
    if rewritten == query.strip():
        logger.info(
            "query rewrite normalized to keep",
            duration_ms=duration_ms,
            action=ACTION_KEEP,
        )
        return RewriteOutcome(query=query, duration_ms=duration_ms, action=ACTION_KEEP)

    effective_action: RewriteAction = result.action
    if effective_action == ACTION_DENOISE and _is_ineffective_denoise(query, rewritten):
        logger.warning(
            "query rewrite ineffective denoise downgraded to expand",
            duration_ms=duration_ms,
            orig_len=len(query.strip()),
            rewritten_len=len(rewritten),
        )
        effective_action = ACTION_EXPAND

    logger.info("query rewrite applied", duration_ms=duration_ms, action=effective_action)
    return RewriteOutcome(query=rewritten, duration_ms=duration_ms, action=effective_action)


__all__ = [
    "ACTION_DENOISE",
    "ACTION_EXPAND",
    "ACTION_KEEP",
    "ACTION_REWRITE",
    "QueryRewrite",
    "RewriteAction",
    "RewriteOutcome",
    "rewrite_query",
]
