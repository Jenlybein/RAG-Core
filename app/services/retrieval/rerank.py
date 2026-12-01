"""重排阶段：融合之后、组装之前（``recall → fuse → rerank``）。

它是 GLOSSARY「检索链路」里「重排」那一步的落地，也是父 spec 降级矩阵里
「重排失败 → 降级：保留融合顺序」这一行的实现。

本模块只做四件事：

1. **有候选、且这次调用要重排，才调 Provider**：空结果、档位不要重排（#78）、本机
   没装重排，都不是重排失败，也都不必花一次大模型调用；
2. **失败即降级**：抛错 / 空返回 / 结构不合法一律回到融合顺序，并给出原因
   ``rerank failed``——一因一码，绝不把异常文本拼进去（调用方按码做判断）。
   降级回的是融合顺序的**前 ``top_n`` 条**，不是整个融合池：返回条数只由 ``top_k``
   决定，这条承诺在失败路径上同样成立；
3. **不吞取消信号**：``except Exception`` 只兜业务失败，``CancelledError`` /
   ``SystemExit`` 这类 ``BaseException`` 继续上抛。与 pipeline 里 ``_split`` 的
   理由完全相同：被取消的请求不该把剩下的活干完；
4. **把「重排到底发生了什么」带回去**：``RerankOutcome`` 里有是否发生、候选数、
   返回数与耗时。日志与响应元数据读的是同一份事实，不会出现「日志说排了、响应没痕迹」。

**是否覆盖已有的降级原因由编排层决定**——先到的原因才是根因（通道故障优先于重排
失败），这条判断留在 ``pipeline`` 里更显眼。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

import structlog

from app.providers.rerank import RerankProvider, get_rerank_provider
from app.providers.upstream_errors import extract_upstream_error
from app.utils.retrieval_fields import with_score_columns

logger = structlog.get_logger(__name__)

# 降级原因：一因一码。与通道故障的两个原因（pipeline 里的 ``REASON_*_FAILED``）
# 同一层级，文案写死，不随异常信息变化。
REASON_RERANK_FAILED = "rerank failed"

#: 重排额度用尽：重排是可选优化，没额度时**跳过**而不是整单拒绝。
#: 它与 ``REASON_RERANK_FAILED`` 分开——「这一步没跑成」与「这一步没额度可跑」
#: 是两件事，混成一个串会让监控分不清「服务挂了」与「该加额度了」。
REASON_RERANK_QUOTA_EXHAUSTED = "rerank quota exhausted"


@dataclass(frozen=True)
class RerankOutcome:
    """一次重排尝试的全部事实：结果、失败原因、以及「发生了什么」。

    ``provider`` / ``model`` 是**身份**（这次是哪种重排、哪个模型），不是状态：状态由
    ``applied`` 与 ``reason`` 表达。没跑重排时它们都是 ``None``——「没有实现可署名」，
    而不是编一个名字出来让人以为排过一遍。失败时仍署名：降级之后最该能回答的，就是
    「刚才试的是哪一种重排」。
    """

    chunks: list[dict]
    reason: str | None
    applied: bool
    candidates: int
    returned: int
    duration_ms: float | None
    provider: str | None = None
    model: str | None = None
    calls: int = 0
    fatal_upstream_error: dict[str, Any] | None = None

    def as_metadata(self) -> dict[str, object]:
        """给响应 ``metadata.retrieval.rerank`` 用：只放可观测的事实，不放内容。"""

        return {
            "applied": self.applied,
            "candidates": self.candidates,
            "returned": self.returned,
            "duration_ms": self.duration_ms,
            "provider": self.provider,
            "model": self.model,
            "calls": self.calls,
        }


async def _default_rerank_provider() -> RerankProvider:
    """缺省工厂的协程外壳（票 #137）。

    生产工厂自己不读库（只读配置），但它必须与注入缝**同形**：评测注入的旧实现要
    ``await`` 一次 Provider 装配，缺省这一条若是同步函数，注入缝就成了「有时可 await、
    有时不可」的两种形状。函数体引用模块级名字而不是在定义处求值，所以
    ``monkeypatch.setattr(模块, "get_rerank_provider", ...)`` 这条既有接缝照旧成立。
    """

    return get_rerank_provider()


async def rerank_stage(
    *,
    query: str,
    queries: Sequence[str] | None = None,
    chunks: list[dict],
    top_n: int,
    enabled: bool,
    provider_factory: Callable[[], Awaitable[RerankProvider]] | None = None,
    quota_exhausted: bool = False,
) -> RerankOutcome:
    """对融合后的候选重排一次；失败时保留融合顺序并给出原因。

    ``top_n`` 是**重排吐出的条数（折叠前）**，不是候选数；**最终返回条数由 ``top_k``
    与折叠共同决定**——折叠开着时召回的深度是 ``top_k × OVERFETCH_FACTOR``，重排对这
    一整池排序后才会折叠回 ``top_k`` 条，所以 ``RerankOutcome.returned`` 记的往往大于
    ``top_k``，这是如实记录而不是多返回。候选的封顶与单条截断在 Provider 里（它才知道
    模型的上下文限制）。

    ``enabled`` 是**这次调用要不要重排**，由编排层按本次的已解析参数传入（#78：档位
    表达意图，部署开关表达「这台机器装没装」，两者的合取已经在平台层算完）。为什么
    不能只靠 ``provider.available``：``quality`` 档要重排、``balanced`` 档不要，而在同一
    台装了重排的机器上两者的 Provider 都是可用的——只问 Provider，就会让「不要重排」的
    那一档也白烧一次模型，而回显里写着 ``rerank: false``。

    **每一条返回路径都截到 ``top_n``**：开启重排时入参 ``chunks`` 是融合池
    （``RERANK_MAX_CANDIDATES``，默认 20），远宽于 ``top_k``。降级路径若原样返回它，
    ``top_k=5`` 的请求碰上重排失败就会拿回 20 条——「返回条数由 top_k 决定」当场失效。
    截断放在这里而不是只放在 Provider 里，是因为失败 / 未开启这两条路径根本不经过
    Provider。

    ``quota_exhausted`` 是**第四种现实**（第 13 步）：这次调用本该重排，但重排额度用尽，
    所以跳过并把 ``rerank quota exhausted`` 记进原因。它与 ``enabled=False`` 走同一段
    代码（都不调 Provider），差别只在原因串——把两者混成同一条路径，调用方就永远看不出
    「我的重排被额度掐掉了」，而那正是最该被告警的一件事。

    ``provider_factory`` 是**注入缝**（票 #116）：缺省仍走 ``get_rerank_provider``
    （既有 monkeypatch 接缝，一行不用改），评测可以显式装配旧的大模型重排做对照。
    工厂以可调用对象传进来而不是在这里直接 import，与 ``hybrid_retrieve`` 里几个
    工厂同形——替换点因此仍然只有一处。

    **工厂现在是协程**（票 #137）：旧实现 ``build_llm_rerank_provider`` 要 ``await`` 一次
    Provider 装配（那次装配读角色指针），所以缺省工厂也被包成一个协程，两层形状一致；
    否则「评测注入的工厂」会比「生产工厂」多一个 ``await``，而那种不对称只会在评测里
    炸。调用点只有一个：下面那一句 ``await factory()``。
    """

    if not chunks:
        # 没有候选：不是失败，也没有「重排发生」可言。
        return RerankOutcome([], None, False, 0, 0, None, calls=0)

    if not enabled:
        # 这次调用不含重排 = 「没有这一步」，与「本机没装重排」是同一件事的两面：
        # 不装配 Provider、不为它花时间，融合顺序原样返回（截到 top_n）。
        kept = list(chunks)[:top_n]
        # 但「本该跑、额度不够所以跳过」是**第三种**事实，必须带上原因（ADR-0032）：
        # 少了这一步而响应里一个字都不提，正是本步要消灭的那种看不见的降级。
        return RerankOutcome(
            kept,
            REASON_RERANK_QUOTA_EXHAUSTED if quota_exhausted else None,
            False,
            len(chunks),
            len(kept),
            None,
            calls=0,
        )

    # 缺省走模块级名字（不是默认参数）：既有用例 monkeypatch 的就是这个名字，默认参数
    # 会在 import 期把旧函数对象焊死在签名里，那条接缝就失效了。缺省这一条**不读库**，
    # 只是把它包成协程，与注入缝同形。
    factory = _default_rerank_provider if provider_factory is None else provider_factory
    provider = await factory()
    if not provider.available:
        # 关闭重排 = 「没有这一步」，不是「排了一遍恰好没变」：不调用、不记耗时，
        # 融合顺序原样返回（截到 top_n）。日志与元数据里的「重排是否发生」才不会被误读。
        kept = list(chunks)[:top_n]
        return RerankOutcome(kept, None, False, len(chunks), len(kept), None, calls=0)

    effective_queries = _resolve_queries(query=query, queries=queries)
    if len(effective_queries) == 1:
        return await _rerank_single(
            provider=provider,
            query=effective_queries[0],
            chunks=chunks,
            top_n=top_n,
        )
    return await _rerank_parallel(
        provider=provider,
        queries=effective_queries,
        chunks=chunks,
        top_n=top_n,
    )


def _resolve_queries(*, query: str, queries: Sequence[str] | None) -> tuple[str, ...]:
    """解析重排用句：传入非空 ``queries`` 时先去首尾空白再按原顺序去重使用，否则回退单句 ``(query,)``。"""

    if queries:
        cleaned = tuple(
            dict.fromkeys(stripped for item in queries if item and (stripped := item.strip()))
        )
        if cleaned:
            return cleaned
    return (query,)


async def _rerank_single(
    *,
    provider: RerankProvider,
    query: str,
    chunks: list[dict],
    top_n: int,
) -> RerankOutcome:
    """单句快路径（`/rag/retrieve`、Stage 0–4 与 ``keep``）：与既有单次重排行为完全一致。"""

    started = time.perf_counter()
    try:
        ranked = await provider.rerank(query=query, chunks=list(chunks), top_n=top_n)
    except Exception as exc:  # noqa: BLE001 - 重排失败必须降级，绝不冒泡成整单失败
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        upstream = extract_upstream_error(exc)
        upstream_log = upstream.log_fields() if upstream is not None else {}
        logger.warning(
            "rerank failed",
            candidates=len(chunks),
            duration_ms=duration_ms,
            # 只记异常类型与脱敏归因，不记原文：异常文案可能夹带提示词或切片内容。
            error=type(exc).__name__,
            provider=upstream_log.get("provider", provider.provider_name),
            capability=upstream_log.get("capability", "rerank"),
            status_code=upstream_log.get("status_code"),
            upstream_code=upstream_log.get("upstream_code"),
            retryable=upstream_log.get("retryable"),
            calls=0,
            attempted_calls=1,
        )
        fatal_upstream = (
            upstream.to_dict() if (upstream is not None and upstream.is_fatal) else None
        )
        return RerankOutcome(
            list(chunks)[:top_n],
            REASON_RERANK_FAILED,
            False,
            len(chunks),
            0,
            duration_ms,
            provider=provider.provider_name,
            model=provider.model_name,
            calls=0,
            fatal_upstream_error=fatal_upstream,
        )

    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    ranked_chunks = list(ranked)[:top_n] if ranked else []
    if not ranked_chunks:
        # 空返回同样算失败：只回一条「重排没结果」比回半截结果更容易排查。
        logger.warning(
            "rerank returned nothing",
            candidates=len(chunks),
            duration_ms=duration_ms,
            provider=provider.provider_name,
            calls=0,
            attempted_calls=1,
        )
        return RerankOutcome(
            list(chunks)[:top_n],
            REASON_RERANK_FAILED,
            False,
            len(chunks),
            0,
            duration_ms,
            provider=provider.provider_name,
            model=provider.model_name,
            calls=0,
        )

    logger.info(
        "rerank applied",
        candidates=len(chunks),
        returned=len(ranked_chunks),
        duration_ms=duration_ms,
        provider=provider.provider_name,
        model=provider.model_name,
        calls=1,
    )
    return RerankOutcome(
        ranked_chunks,
        None,
        True,
        len(chunks),
        len(ranked_chunks),
        duration_ms,
        provider=provider.provider_name,
        model=provider.model_name,
        calls=1,
    )


async def _rerank_parallel(
    *,
    provider: RerankProvider,
    queries: tuple[str, ...],
    chunks: list[dict],
    top_n: int,
) -> RerankOutcome:
    """双路/多路并行重排（#241）：每路对完整融合池打分，再按同尺度 ``max(score)`` 融合取优。"""

    call_count = len(queries)
    pool_size = len(chunks)
    started = time.perf_counter()
    results: list[Any] = list(
        await asyncio.gather(
            *(
                provider.rerank(query=q, chunks=[dict(c) for c in chunks], top_n=pool_size)
                for q in queries
            ),
            return_exceptions=True,
        )
    )
    duration_ms = round((time.perf_counter() - started) * 1000, 2)

    # 非 Exception 的取消 / 系统异常绝不吞掉：必须在处理业务失败之前原样上抛。
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, Exception):
            raise result

    succeeded: list[tuple[int, list[dict]]] = []
    first_fatal: dict[str, Any] | None = None
    for branch_index, result in enumerate(results):
        if isinstance(result, Exception):
            upstream = extract_upstream_error(result)
            if first_fatal is None and upstream is not None and upstream.is_fatal:
                first_fatal = upstream.to_dict()
            upstream_log = upstream.log_fields() if upstream is not None else {}
            logger.warning(
                "rerank branch failed",
                branch=branch_index,
                candidates=pool_size,
                duration_ms=duration_ms,
                # 只记异常类型、分支序号与脱敏归因，绝不记原句或改写句原文。
                error=type(result).__name__,
                provider=upstream_log.get("provider", provider.provider_name),
                capability=upstream_log.get("capability", "rerank"),
                status_code=upstream_log.get("status_code"),
                upstream_code=upstream_log.get("upstream_code"),
                retryable=upstream_log.get("retryable"),
            )
            continue
        branch_chunks = list(result) if result else []
        if not branch_chunks:
            logger.warning(
                "rerank branch returned nothing",
                branch=branch_index,
                candidates=pool_size,
                duration_ms=duration_ms,
                provider=provider.provider_name,
            )
            continue
        succeeded.append((branch_index, branch_chunks))

    if not succeeded:
        logger.warning(
            "rerank failed",
            candidates=pool_size,
            duration_ms=duration_ms,
            provider=provider.provider_name,
            calls=0,
            attempted_calls=call_count,
        )
        return RerankOutcome(
            list(chunks)[:top_n],
            REASON_RERANK_FAILED,
            False,
            pool_size,
            0,
            duration_ms,
            provider=provider.provider_name,
            model=provider.model_name,
            calls=0,
            fatal_upstream_error=first_fatal,
        )

    if len(succeeded) == 1:
        _, surviving = succeeded[0]
        ranked_chunks = surviving[:top_n]
    else:
        ranked_chunks = _fuse_rerank_branches(chunks, succeeded, top_n=top_n)

    effective_calls = len(succeeded)
    logger.info(
        "rerank applied",
        candidates=pool_size,
        returned=len(ranked_chunks),
        duration_ms=duration_ms,
        provider=provider.provider_name,
        model=provider.model_name,
        calls=effective_calls,
        attempted_calls=call_count,
        branches_succeeded=effective_calls,
    )
    return RerankOutcome(
        ranked_chunks,
        None,
        True,
        pool_size,
        len(ranked_chunks),
        duration_ms,
        provider=provider.provider_name,
        model=provider.model_name,
        calls=effective_calls,
        fatal_upstream_error=first_fatal,
    )


def _candidate_key(chunk: dict[str, Any]) -> tuple[Any, str]:
    return (chunk.get("kb_id"), str(chunk["chunk_id"]))


def _rerank_score(row: dict[str, Any]) -> float:
    raw = row.get("rerank_score")
    if raw is None:
        raw = row.get("score")
    return float(raw) if raw is not None else 0.0


def _fuse_rerank_branches(
    original_chunks: list[dict],
    succeeded_branches: list[tuple[int, list[dict]]],
    *,
    top_n: int,
) -> list[dict]:
    """按候选键 ``(kb_id, chunk_id)`` 融合多路重排结果：取 ``max(score)``，原五列字段完整保留。

    确定性兜底序：``(-max_score, -raw_branch_score, original_fused_index)``。
    """

    original_index: dict[tuple[Any, str], int] = {}
    original_rows: dict[tuple[Any, str], dict[str, Any]] = {}
    for index, chunk in enumerate(original_chunks):
        key = _candidate_key(chunk)
        if key not in original_index:
            original_index[key] = index
            original_rows[key] = chunk

    max_scores: dict[tuple[Any, str], float] = {}
    raw_branch_scores: dict[tuple[Any, str], float] = {}
    fallback_rows: dict[tuple[Any, str], dict[str, Any]] = {}

    for branch_index, branch_chunks in succeeded_branches:
        for row in branch_chunks:
            key = _candidate_key(row)
            score = _rerank_score(row)
            if key not in max_scores or score > max_scores[key]:
                max_scores[key] = score
            if branch_index == 0 and (
                key not in raw_branch_scores or score > raw_branch_scores[key]
            ):
                raw_branch_scores[key] = score
            if key not in fallback_rows:
                fallback_rows[key] = row

    fallback_idx = len(original_chunks)
    ordered_keys = sorted(
        max_scores,
        key=lambda key: (
            -max_scores[key],
            -raw_branch_scores.get(key, float("-inf")),
            original_index.get(key, fallback_idx),
        ),
    )

    fused: list[dict] = []
    for key in ordered_keys[:top_n]:
        base = original_rows.get(key, fallback_rows[key])
        fused_score = max_scores[key]
        fused.append(
            {
                **with_score_columns(base),
                "score": fused_score,
                "rerank_score": fused_score,
            }
        )
    return fused
