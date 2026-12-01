"""查询加工的编排入口：把用户那句话加工成「召回用几句 + 归因用一句」。

第 13 步起有两种调用形态，由**端点**决定，不再由密钥配置里的开关决定：

* ``direct_query``：恒等变换（`/rag/retrieve` 用，零模型调用）；
* ``optimize_for_rewrite``：调一次模型做改写（`/rag/rewrite` 用，1 次模型调用）。
  改写失败按 ``50003`` 上抛，不在这里吞。

谁用哪一句（这一句是本模块存在的理由）：

* ``recall_queries`` → **两路召回都搜**（``direct`` / ``keep`` 为单句原句，``expand`` 为
  原句 + 改写句，``denoise`` 为去噪改写句单句；向量路逐句嵌、关键词路逐句查，多句按池内 RRF ``k=60`` 合并）；
* ``rerank_queries`` → **重排用句**（``direct`` / ``keep`` 单次原句重排，``expand`` 对
  同一融合池并发双路重排并按 ``max(score)`` 取优，``denoise`` 仅以去噪改写句单次重排，彻底隔离有毒原句）；
* ``effective_query`` → **只进响应 metadata 供归因**（「这次改写说了什么」），
  内部没有任何消费者。

**改写区分「扩展并集（expand）」与「去噪替换（denoise）」**：
* ``expand`` 面向无毒口语/现象/中英缩写问句：原句与改写句都搜一次，各自的那份命中合成一个候选池
  再进既有 RRF，并并发双路重排取 ``max(score)``，两者各能捞到对方捞不到的切片；
* ``denoise`` 面向含显式否定/排除实体或高密度无关噪音背景的长工单问句：原句本身带有毒词会拉偏召回
  并把干扰文档在重排中顶进前排，因此仅用剥离噪音与被排除实体后的改写句主导召回与重排。

**同义词扩展已下线**（第 15 步）：词表是库级人工配置，覆盖面与维护成本都不划算；
字面那一路现在吃的是 ``recall_queries``（原句 / 改写句），不再有第三句「扩展出来的」句子。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Literal

from app.services.query.rewrite import (
    ACTION_DENOISE,
    ACTION_EXPAND,
    ACTION_KEEP,
    rewrite_query,
)

#: 查询加工动作：``direct``（原句直查）、``keep``（保留原句）、``expand``（双路并集）、``denoise``（去噪替换）。
QueryAction = Literal["direct", "keep", "expand", "denoise"]
ACTION_DIRECT: QueryAction = "direct"


@dataclass(frozen=True)
class QueryProcessResult:
    """一次查询加工的结果：**召回用句** + **重排用句** + **动作** + **改写句（归因用）** + 耗时。

    ``recall_queries`` 与 ``rerank_queries`` 在 ``direct`` / ``keep`` 下均为单元素 ``(原句,)``，
    走单句快路径；在 ``expand`` 下均为双元素 ``(原句, 改写句)``（顺序固定，原句在前）；
    在 ``denoise`` 下均为单元素 ``(改写句,)``，彻底阻断有毒原句污染召回与重排。

    ``effective_query`` 与召回用的句子可能相同（改写器判 ``keep`` 或原句返回时）：它在这里
    是为了让人们在事后回答「这次模型把问题改成了什么」——q16 那次退化当年正是因为答不出
    这个问题而无法归因。

    ``rewrite_applied`` 是这次加工经过了改写阶段（即 ``/rag/rewrite``）的标记：它进
    ``metadata.retrieval.query_optimization``，与 ``action`` 一起用于事后归因。
    """

    raw_query: str
    effective_query: str
    recall_queries: tuple[str, ...]
    rerank_queries: tuple[str, ...]
    action: QueryAction
    rewrite_applied: bool
    duration_ms: float


def direct_query(query: str) -> QueryProcessResult:
    """恒等变换：用句就是原句。``/rag/retrieve`` 用它，一次模型都不调。"""

    return QueryProcessResult(
        raw_query=query,
        effective_query=query,
        recall_queries=(query,),
        rerank_queries=(query,),
        action=ACTION_DIRECT,
        rewrite_applied=False,
        duration_ms=0.0,
    )


async def optimize_for_rewrite(
    *,
    query: str,
    rewrite_hint: str | None = None,
) -> QueryProcessResult:
    """改写一次 → 按三态判定返回单句快路径（``keep``）、双句并集（``expand``）或去噪替换（``denoise``）。

    ``rewrite_hint`` 由调用方传进来：本模块不查库、不认识 ``KnowledgeBase``。多库检索时
    调用方在可见性预校验那一次已经把库行拿在手上，这里再查一次库就会变成「每个库两次查询」。
    """

    started = time.perf_counter()
    rewrite = await rewrite_query(query=query, hint=rewrite_hint)
    rewritten = rewrite.query.strip()

    if rewrite.action == ACTION_KEEP or not rewritten or rewritten == query.strip():
        effective_query = query
        queries: tuple[str, ...] = (query,)
        action: QueryAction = ACTION_KEEP
    elif rewrite.action == ACTION_DENOISE:
        effective_query = rewritten
        queries = (rewritten,)
        action = ACTION_DENOISE
    else:
        effective_query = rewritten
        queries = tuple(dict.fromkeys(text for text in (query, effective_query) if text.strip()))
        action = ACTION_KEEP if len(queries) <= 1 else ACTION_EXPAND

    return QueryProcessResult(
        raw_query=query,
        effective_query=effective_query,
        recall_queries=queries,
        rerank_queries=queries,
        action=action,
        rewrite_applied=True,
        duration_ms=round((time.perf_counter() - started) * 1000, 2),
    )


__all__ = [
    "ACTION_DIRECT",
    "QueryAction",
    "QueryProcessResult",
    "direct_query",
    "optimize_for_rewrite",
]
