"""多句召回的并集规则：**两路共用一份**（#31 起是向量，第 15 步起关键词也用，#241 升级为池内 RRF）。

为什么要单独一个模块：向量一路（``vector_recall``）与关键词一路（``pipeline._keyword_branch``）
都要做同一件事——「同一个查询里查了几句」折叠成一路结果，而它们对这件事的约定必须**完全一致**。
放在各自文件里，早晚会出现两套去重规则，而差别不会报错，只会让同一批切片在两条路上的名次不一样。

为什么多句合并改为**池内按名次 RRF（``k=60``）**（#241）：不同查询的 BM25 原始分无界且受查询
长度与词项 IDF 影响剧烈，按跨查询原始分取最大值排序会让分值尺度更大的那句把另一句的高名次精确
命中挤出召回池。池内 RRF 只按各批次名次累加 ``1 / (60 + rank)``，彻底消除分值尺度偏置，同时
自然提升双句共识切片的名次；展示用 ``score`` 字段仍保留各批次原始分最大值以兼容既有字段语义。
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.services.retrieval.fusion import DEFAULT_RRF_K

# 池内 RRF 平滑常数默认值（运行时动态读取 ``settings.RRF_K``）。
INTRA_CHANNEL_RRF_K = DEFAULT_RRF_K


def _score(row: dict) -> float:
    return float(row.get("score") or 0.0)


def merge_rows(ranked_batches: list[list[dict]]) -> list[dict]:
    """把每次查询各自的召回列表并成**一个**池：唯一键 ``(kb_id, chunk_id)``。

    * 单批次（``len == 1``）：直接返回原列表的浅拷贝、**不排序**，确保单句路径（`/rag/retrieve`、
      Stage 0–4 与 ``keep`` 快路径）逐字节不变；
    * 多批次（``len >= 2``）：按池内 RRF（``k=60``，跨批次累加 ``1.0 / (60 + rank)``）排序，
      确定性兜底键为 ``(-intra_rrf, min_rank, -max_raw_score, kb_id or "", chunk_id)``。
      同一命中保留名次更好的那份整行（content / title 等跟着最佳名次走），展示用 ``score``
      保留各批次原始分最大值。

    ``kb_id`` 允许为 ``None``（向量库的行理论上有，但旧数据不一定有）：键用
    ``(row.get("kb_id"), chunk_id)``，两个 ``None`` 的库 id 会互相覆盖——这只在
    「同一 chunk_id 出现在两个没有 kb_id 的库里」时发生，现实中不存在（chunk id 全局唯一）。
    """

    if len(ranked_batches) == 1:
        return list(ranked_batches[0])

    merged: dict[tuple[Any, str], dict] = {}
    best_rank: dict[tuple[Any, str], int] = {}
    rrf_scores: dict[tuple[Any, str], float] = {}
    max_raw_scores: dict[tuple[Any, str], float] = {}

    rrf_k = settings.RRF_K
    for rows in ranked_batches:
        seen_in_batch: set[tuple[Any, str]] = set()
        for rank, row in enumerate(rows, start=1):
            key = (row.get("kb_id"), str(row["chunk_id"]))
            if key in seen_in_batch:
                continue
            seen_in_batch.add(key)

            raw_score = _score(row)
            rrf_scores[key] = rrf_scores.get(key, 0.0) + 1.0 / (rrf_k + rank)

            entry = merged.get(key)
            if entry is None:
                merged[key] = dict(row)
                best_rank[key] = rank
                max_raw_scores[key] = raw_score
                continue

            best_score = max(max_raw_scores[key], raw_score)
            max_raw_scores[key] = best_score
            entry["score"] = best_score
            if rank < best_rank[key]:
                best_rank[key] = rank
                merged[key] = dict(row)
                merged[key]["score"] = best_score

    ordered_keys = sorted(
        merged,
        key=lambda key: (
            -rrf_scores[key],
            best_rank[key],
            -max_raw_scores[key],
            key[0] or "",
            key[1],
        ),
    )
    return [merged[key] for key in ordered_keys]


__all__ = ["INTRA_CHANNEL_RRF_K", "merge_rows"]
