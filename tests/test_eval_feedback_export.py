"""低分反馈导出为待标注评测集草稿的离线单测（#231）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.eval.feedback_export import export_low_score_feedback_draft


class _FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)


class _FakeAsyncDB:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self.executed: list[Any] = []

    async def execute(self, stmt: Any, *_args: Any, **_kwargs: Any) -> _FakeResult:
        self.executed.append(stmt)
        return _FakeResult(self._rows)


@pytest.mark.asyncio
async def test_export_low_score_feedback_draft_filters_and_dedups() -> None:
    now = datetime.now(timezone.utc)
    rows = [
        {
            "log_id": "log-1",
            "score": 1,
            "created_at": now - timedelta(days=1),
            "tenant_id": "t1",
            "trace_id": "tr-1",
            "kb_ids": ["kb-a"],
        },
        {
            "log_id": "log-2",
            "score": 2,
            "created_at": now - timedelta(days=2),
            "tenant_id": "t1",
            "trace_id": "tr-2",
            "kb_ids": ["kb-a"],
        },
        {
            "log_id": "log-3",
            "score": 5,  # 高分不应导出
            "created_at": now - timedelta(days=1),
            "tenant_id": "t1",
            "trace_id": "tr-3",
            "kb_ids": ["kb-a"],
        },
    ]
    queries = {
        "tr-1": "退款多久到账",
        "tr-2": "退款 多久 到账",  # 规范化后与 tr-1 相同，应去重
        "tr-3": "高分问题",
    }
    db = _FakeAsyncDB(rows)

    draft = await export_low_score_feedback_draft(
        db,
        max_score=2,
        days=7,
        limit=50,
        query_of=lambda tid: queries[tid],
    )

    assert draft["k"] == 5
    assert len(draft["questions"]) == 1
    q = draft["questions"][0]
    assert q["id"] == "fb-log-1"
    assert q["type"] == "candidate"
    assert q["slice"] == ""
    assert q["query"] == "退款多久到账"
    assert q["relevant"] == []
    assert q["trap"] == []
    assert "tr-1" in q["note"]
    assert draft["meta"]["exported_count"] == 1

    # 补齐金标区间后草稿直接通过 validate_dataset
    from app.eval.dataset import validate_dataset

    corpus = {"doc1": "# 政策\n\n退款将在 3 个工作日内原路退回。\n"}
    annotated = {
        "k": draft["k"],
        "questions": [
            {
                **q,
                "relevant": [{"document": "doc1", "start": 0, "end": len(corpus["doc1"])}],
            }
        ],
    }
    assert validate_dataset(annotated, corpus).ok is True


@pytest.mark.asyncio
async def test_feedback_export_draft_with_slices_validates_against_multiformat_corpus(
    tmp_path,
) -> None:
    """低分反馈导出的草稿（含 slice 字段）补全标注后可同时通过多格式多数据集语料校验。"""
    from app.eval.dataset import load_corpus, validate_dataset

    now = datetime.now(timezone.utc)
    rows = [
        {
            "log_id": "log-10",
            "score": 1,
            "created_at": now - timedelta(days=1),
            "tenant_id": "t1",
            "trace_id": "tr-10",
            "kb_ids": ["kb-hard"],
        },
        {
            "log_id": "log-11",
            "score": 2,
            "created_at": now - timedelta(days=1),
            "tenant_id": "t1",
            "trace_id": "tr-11",
            "kb_ids": ["kb-hard"],
        },
    ]
    queries = {
        "tr-10": "旧型号故障码与现行替换方案分别是什么？",
        "tr-11": "哈哈哈在吗！！！",
    }
    draft = await export_low_score_feedback_draft(
        _FakeAsyncDB(rows),
        max_score=2,
        days=7,
        limit=20,
        query_of=lambda tid: queries[tid],
    )
    assert len(draft["questions"]) == 2
    assert all("slice" in q for q in draft["questions"])

    corpus_dir = tmp_path / "hard_corpus"
    corpus_dir.mkdir()
    (corpus_dir / "spec.html").write_text(
        "<html><body><h1>故障码手册</h1><p>E-404 现行替换方案为升级固件至 v4.2。</p></body></html>",
        encoding="utf-8",
    )
    corpus = load_corpus(corpus_dir)

    annotated = {
        "k": draft["k"],
        "questions": [
            {
                **draft["questions"][0],
                "type": "sequential_multihop",
                "slice": "sequential_multihop",
                "relevant": [
                    {"document": "spec", "start": 0, "end": len(corpus["spec"])},
                ],
            },
            {
                **draft["questions"][1],
                "type": "no_content",
                "slice": "negative_guard",
                "relevant": [],
            },
        ],
    }
    report = validate_dataset(annotated, corpus)
    assert report.ok is True
    assert report.stats["answerable"] == 1
    assert report.stats["excluded"] == {"no_content": 1}
