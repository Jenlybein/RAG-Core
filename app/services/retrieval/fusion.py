"""检索编排的纯函数部分：RRF 融合。

**这个模块不碰数据库、不碰网络**：输入是两路召回的切片列表，输出是一个有序列表。
这样「融合分与手算一致」「同分顺序可复现」这两件事都能在离线单测里钉死，
不必启动应用、不必连 PostgreSQL（见 tests/test_rrf_fusion.py）。

公式（父 spec「融合契约」）：``score(d) = 1/(k + 向量名次) + 1/(k + 关键词名次)``，
某一路未召回该文档时该项不累加。``k=60`` 写死——它一旦可调，同一档位在不同调用方
那里就是不同的检索链路，评测与复现都做不了。

三件「不属于算法、属于可复现性」的约定，全部落在本模块：

* 唯一键是 ``(kb_id, chunk_id)`` 而不是 ``chunk_id``：跨库同名切片是两条结果；
* 名次是**该路召回列表里的位置**（从 1 开始），不是分数排序后的位置；
* 同分必须有确定性 tie-breaker：融合分降序 → 双路命中优先 → 两路中最佳名次 →
  ``kb_id`` → ``chunk_id``。没有它，同分顺序就取决于哪一路先返回。
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.utils.retrieval_fields import with_score_columns

# 融合常数默认值（运行时未显式传 rrf_k 时动态读取 ``settings.RRF_K``）。
DEFAULT_RRF_K = 60


def fuse_by_rrf(
    vector_chunks: list[dict],
    bm25_chunks: list[dict],
    *,
    rrf_k: int | None = None,
    vector_weight: float | None = None,
    bm25_weight: float | None = None,
    top_n: int,
) -> list[dict]:
    """把两路召回揉成一个有序列表；纯函数，同样输入必得同样输出。

    ``rrf_k`` / ``vector_weight`` / ``bm25_weight`` 未显式传时读取运行时热配置
    （``settings.RRF_K`` / ``settings.RRF_VECTOR_WEIGHT`` / ``settings.RRF_BM25_WEIGHT``，
    缺省 ``k=60``、等权 ``1.0 : 1.0``）；公式为：
    ``score(d) = w_vec/(k + 向量名次) + w_bm25/(k + 关键词名次)``。

    每路切片只需 ``kb_id`` / ``chunk_id`` / ``document_id`` / ``score``，其余字段
    （``title`` / ``content``）原样带给调用方。返回的每条都补齐五个分列字段
    （见 ``app.utils.retrieval_fields.with_score_columns``）：``vector_score`` /
    ``bm25_score`` / ``vector_rank`` / ``bm25_rank`` / ``rrf_score``，未命中的那一路
    是 ``None`` 而不是 0。
    """

    effective_k = settings.RRF_K if rrf_k is None else rrf_k
    if effective_k <= 0:
        # 分母必须为正：k 是「让靠后名次衰减得慢一点」的平滑量，不是业务参数。
        raise ValueError(f"rrf_k 必须为正数，当前是 {effective_k!r}")

    effective_vec_w = (
        float(settings.RRF_VECTOR_WEIGHT) if vector_weight is None else float(vector_weight)
    )
    effective_bm25_w = (
        float(settings.RRF_BM25_WEIGHT) if bm25_weight is None else float(bm25_weight)
    )
    if (
        effective_vec_w < 0.0
        or effective_bm25_w < 0.0
        or (effective_vec_w + effective_bm25_w) <= 0.0
    ):
        raise ValueError(
            "RRF 两路权重必须非负且至少一路大于 0，"
            f"当前 vector_weight={effective_vec_w!r}, bm25_weight={effective_bm25_w!r}"
        )

    merged: dict[tuple[str | None, str], dict] = {}

    for chunks, prefix, weight in (
        (vector_chunks, "vector", effective_vec_w),
        (bm25_chunks, "bm25", effective_bm25_w),
    ):
        for rank, chunk in enumerate(chunks, start=1):
            key: tuple[str | None, str] = (chunk.get("kb_id"), str(chunk["chunk_id"]))
            entry = merged.get(key)
            if entry is None:
                # 五列字段由 ``with_score_columns`` 一次性补齐（rrf 从 0.0 开始累加）。
                entry = with_score_columns(
                    {
                        "document_id": chunk["document_id"],
                        "chunk_id": chunk["chunk_id"],
                        "kb_id": chunk.get("kb_id"),
                        "title": chunk.get("title", ""),
                        "content": chunk.get("content", ""),
                    },
                    rrf_score=0.0,
                )
                merged[key] = entry
            entry[f"{prefix}_rank"] = rank
            entry[f"{prefix}_score"] = chunk.get("score")
            entry["rrf_score"] += weight / (effective_k + rank)

    ordered = sorted(merged.values(), key=_fusion_sort_key)
    return [{**entry, "score": entry["rrf_score"]} for entry in ordered[:top_n]]


def _fusion_sort_key(entry: dict[str, Any]) -> tuple:
    """确定性排序键，顺序即契约：

    融合分降序 → 双路命中优先 → 两路中最佳名次 →（双路对称同分时向量名次优先、向量分降序）→
    ``kb_id`` → ``chunk_id``。

    单路命中同分（如一方仅向量第 1、另一方仅关键词第 1）保持既有 ``kb_id → chunk_id`` 契约；
    双路对称同分（如 ``v#1+b#2`` 对 ``v#2+b#1``）则按向量语义名次与余弦相似度决胜，避免落入
    ``chunk_id`` UUID 字典序盲排。
    """

    ranks = [rank for rank in (entry["vector_rank"], entry["bm25_rank"]) if rank is not None]
    dual_tie_vec_rank = (
        entry["vector_rank"] if len(ranks) == 2 and entry["vector_rank"] is not None else 0
    )
    dual_tie_vec_score = (
        -float(entry["vector_score"])
        if len(ranks) == 2 and isinstance(entry.get("vector_score"), (int, float))
        else 0.0
    )
    return (
        -entry["rrf_score"],
        -len(ranks),
        min(ranks),
        dual_tie_vec_rank,
        dual_tie_vec_score,
        entry["kb_id"] or "",
        entry["chunk_id"],
    )
