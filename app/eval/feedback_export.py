"""从线上低分检索反馈导出待标注评测集草稿（#231）。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.retrieval_feedback import RetrievalFeedback
from app.models.usage_event import UsageEvent


def normalize_query(query: str) -> str:
    """规范化问句用于去重（去除全部空白与全角空格，保留大小写）。"""

    return "".join(query.split()).replace("\u3000", "")


def _build_langfuse_query_reader() -> Callable[[str], str]:
    """构造基于 Langfuse observations 的问句读取器；不可用时直接抛错。"""

    from app.observability.langfuse_reader import (
        LangfuseReadError,
        _resolve_client,
        fetch_observations,
    )

    try:
        client = _resolve_client()
    except LangfuseReadError as exc:
        raise RuntimeError(f"观测服务不可用（{exc.reason}）：无法获取问句原文") from exc

    def _query_of(trace_id: str) -> str:
        try:
            observations = fetch_observations(trace_id, client=client)
        except LangfuseReadError as exc:
            raise RuntimeError(
                f"trace {trace_id} 读取失败（{exc.reason}）：观测服务不可用"
            ) from exc

        for observation in observations or ():
            metadata = getattr(observation, "metadata", None)
            if not isinstance(metadata, dict):
                continue
            query = metadata.get("query")
            if isinstance(query, str) and query.strip():
                return query
        raise RuntimeError(f"trace {trace_id}: 观测服务里没有问句原文")

    return _query_of


def _to_utc_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


async def export_low_score_feedback_draft(
    db: AsyncSession,
    *,
    max_score: int = 2,
    days: int = 30,
    limit: int = 50,
    k: int = 5,
    kb_ids: Sequence[str] | None = None,
    tenant_id: str | None = None,
    query_of: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """查询低分 ``retrieval_feedback``（关联 ``usage_events``），组装为待标注草稿集 JSON。"""

    if max_score < 1 or max_score > 5:
        raise ValueError("max_score 必须在 1..5 之间")
    if days < 1:
        raise ValueError("days 必须 >= 1")
    if limit < 1 or limit > 500:
        raise ValueError("limit 必须在 1..500 之间")

    now_utc = datetime.now(timezone.utc)
    cutoff_naive = (now_utc - timedelta(days=days)).replace(tzinfo=None)
    cutoff_utc = now_utc - timedelta(days=days)

    stmt = (
        select(
            RetrievalFeedback.log_id.label("log_id"),
            RetrievalFeedback.score.label("score"),
            RetrievalFeedback.created_at.label("created_at"),
            UsageEvent.tenant_id.label("tenant_id"),
            UsageEvent.trace_id.label("trace_id"),
            UsageEvent.kb_ids.label("kb_ids"),
        )
        .join(UsageEvent, UsageEvent.id == RetrievalFeedback.log_id)
        .where(
            RetrievalFeedback.score <= max_score,
            RetrievalFeedback.created_at >= cutoff_naive,
        )
        .order_by(RetrievalFeedback.created_at.desc())
        .limit(limit * 3)
    )
    if tenant_id:
        stmt = stmt.where(UsageEvent.tenant_id == tenant_id)

    result = await db.execute(stmt)
    rows = result.mappings().all()

    wanted_kbs = set(kb_ids or ())
    filtered_rows: list[dict[str, Any]] = []
    for row in rows:
        score_val = int(row["score"])
        if score_val > max_score:
            continue
        if tenant_id and str(row.get("tenant_id") or "") != tenant_id:
            continue
        row_kbs = tuple(str(x) for x in (row.get("kb_ids") or ()))
        if wanted_kbs and not (set(row_kbs) & wanted_kbs):
            continue
        created_dt = _to_utc_datetime(row.get("created_at"))
        if created_dt is not None and created_dt < cutoff_utc:
            continue
        filtered_rows.append(
            {
                "log_id": str(row["log_id"]),
                "trace_id": str(row["trace_id"]),
                "tenant_id": str(row["tenant_id"]),
                "kb_ids": row_kbs,
                "score": score_val,
            }
        )

    reader = query_of or _build_langfuse_query_reader()
    seen_queries: set[str] = set()
    questions: list[dict[str, Any]] = []

    for item in filtered_rows:
        if len(questions) >= limit:
            break
        raw_query = reader(item["trace_id"]).strip()
        if not raw_query:
            raise RuntimeError(f"trace {item['trace_id']}: 观测服务返回了空的问句原文")
        norm = normalize_query(raw_query)
        if norm in seen_queries:
            continue
        seen_queries.add(norm)
        kb_text = ",".join(item["kb_ids"])
        questions.append(
            {
                "id": f"fb-{item['log_id']}",
                "type": "candidate",
                "slice": "",
                "query": raw_query,
                "relevant": [],
                "trap": [],
                "note": (
                    f"score={item['score']}; log_id={item['log_id']}; "
                    f"trace_id={item['trace_id']}; kb_ids={kb_text}"
                ),
            }
        )

    return {
        "k": k,
        "questions": questions,
        "meta": {
            "source": "retrieval_feedback",
            "max_score": max_score,
            "days": days,
            "matched_rows": len(filtered_rows),
            "exported_count": len(questions),
        },
    }
