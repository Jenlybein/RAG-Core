"""双轨评测 PostgreSQL 持久化、三层渐进式 API、多格式 LRU 读取与回填 CLI 验收（ADR-0012）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import ForeignKeyConstraint

from app.api.routes import console_eval as ce
from app.core.exceptions import AppError, ErrorCode
from app.db.base import Base
from app.eval.backfill import backfill_eval_runs_to_db
from app.eval.cli import build_parser
from app.eval.corpus_reader import (
    clear_corpus_doc_cache,
    read_corpus_file_text,
    slice_text_excerpt,
)
import app.models as models
from app.models.eval_run import EvalRunType
from app.models.ragas_eval import RagasEvalCase, RagasEvalRun
from app.repositories.eval_case_repository import (
    build_eval_case_row_values,
    build_ragas_case_row_values,
    collect_ragas_chunk_ids,
    compact_endpoints_summary,
)
from app.services.side_evidence import run_multi_endpoint_side_evidence
from app.tasks.eval_tasks import _stage_result_from_detail_dict


def test_new_eval_tables_registered_and_have_no_foreign_keys() -> None:
    """三张新表必须注册在 Base.metadata 与 app.models.__all__ 中，且遵守仓库零外键约定。"""

    for name in ("EvalRunCase", "RagasEvalRun", "RagasEvalCase"):
        assert name in models.__all__

    for tbl_name in ("eval_run_cases", "ragas_eval_runs", "ragas_eval_cases"):
        assert tbl_name in Base.metadata.tables
        tbl = Base.metadata.tables[tbl_name]
        assert not tbl.foreign_keys, tbl_name
        assert not [c for c in tbl.constraints if isinstance(c, ForeignKeyConstraint)], tbl_name


def test_excerpt_and_chunk_content_are_stripped_before_db_persistence() -> None:
    """守住零原文落库边界：写入 detail_json 前强制剥离 excerpt / preview / content。"""

    std_row = build_eval_case_row_values(
        "run-1",
        "stage7",
        {
            "id": "hq001",
            "query": "跨跳查询",
            "expected": [{"document": "doc1", "start": 0, "end": 10, "preview": "敏感原文"}],
            "returned": [{"document": "doc1", "start": 0, "end": 10, "excerpt": "敏感原文"}],
            "decomposition": {
                "sub_results": [
                    {
                        "sub_query": "子问",
                        "chunks": [{"document": "doc1", "excerpt": "子问原文", "content": "x"}],
                    }
                ]
            },
            "research": {
                "hops": [
                    {
                        "step": "search",
                        "queries": [
                            {
                                "query": "跳查",
                                "chunks": [
                                    {
                                        "document": "doc1",
                                        "excerpt": "多跳原文",
                                        "retrieval_text": "y",
                                    }
                                ],
                            }
                        ],
                    }
                ]
            },
        },
        case_order=0,
    )
    assert std_row is not None
    det = std_row["detail_json"]
    assert "preview" not in det["expected"][0]
    assert "excerpt" not in det["returned"][0]
    assert "excerpt" not in det["decomposition"]["sub_results"][0]["chunks"][0]
    assert "content" not in det["decomposition"]["sub_results"][0]["chunks"][0]
    assert "excerpt" not in det["research"]["hops"][0]["queries"][0]["chunks"][0]
    assert "retrieval_text" not in det["research"]["hops"][0]["queries"][0]["chunks"][0]

    ragas_row = build_ragas_case_row_values(
        "20261206T000000Z",
        "research",
        {
            "id": "r1",
            "type": "multi_hop",
            "question": "问题",
            "cp": 0.5,
            "cr": 0.9,
            "faithfulness": 0.8,
            "answer_relevancy": 0.6,
            "retrieved_chunks": [{"chunk_id": "c1", "content": "原文", "excerpt": "摘要"}],
            "retrieval_trace": {
                "endpoint": "research",
                "latency_ms": 123.4,
                "hops": [
                    {
                        "step": "search",
                        "queries": [
                            {"query": "q", "chunks": [{"chunk_id": "c2", "content": "原文2"}]}
                        ],
                    }
                ],
            },
        },
        case_order=3,
    )
    assert ragas_row is not None
    assert ragas_row["min_score"] == 0.5
    assert ragas_row["avg_score"] == pytest.approx(0.7)
    assert ragas_row["latency_ms"] == 123.4
    r_det = ragas_row["detail_json"]
    assert "content" not in r_det["retrieved_chunks"][0]
    assert "excerpt" not in r_det["retrieved_chunks"][0]
    assert "content" not in r_det["retrieval_trace"]["hops"][0]["queries"][0]["chunks"][0]
    assert collect_ragas_chunk_ids(r_det) == ["c1", "c2"]


def test_corpus_reader_parses_multiformat_and_caches_by_mtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """支持 .md/.txt/.html/.pdf/.docx 单篇按需解析与 (path, mtime_ns, size) LRU 缓存及失效。"""

    clear_corpus_doc_cache()
    md_file = tmp_path / "guide.md"
    md_file.write_bytes(b"line1\r\nline2\r\nline3")
    assert read_corpus_file_text(md_file) == "line1\nline2\nline3"
    assert slice_text_excerpt("line1\nline2\nline3", 6, 11) == "line2"

    # 更新内容后 mtime/size 变化自动失效
    md_file.write_bytes(b"updated-body-content")
    st = md_file.stat()
    os.utime(md_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert read_corpus_file_text(md_file) == "updated-body-content"

    # 非纯文本格式经生产 parser 注册表（pdf_ocr_mode="off"）解析并命中 LRU 缓存
    pdf_file = tmp_path / "manual.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 fake")
    parse_calls: list[tuple[str, str]] = []

    class _FakeRegistry:
        def parse(self, raw: bytes, *, filename: str) -> Any:
            parse_calls.append((filename, str(len(raw))))
            return SimpleNamespace(content="# Manual\r\nBody text")

    import app.providers.parsers as parsers_mod

    monkeypatch.setattr(
        parsers_mod,
        "get_parser_registry",
        lambda *, pdf_ocr_mode="off": _FakeRegistry() if pdf_ocr_mode == "off" else None,
    )
    assert read_corpus_file_text(pdf_file) == "# Manual\nBody text"
    assert read_corpus_file_text(pdf_file) == "# Manual\nBody text"
    assert len(parse_calls) == 1


@pytest.mark.asyncio
async def test_standard_and_ragas_l2_return_not_found_instead_of_silent_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """L2 单题目标阶段/接口缺失时必须显式 NOT_FOUND，绝不静默回退到其他阶段/接口。"""

    class _FakeStdRun:
        id = "run-std"
        dataset_id = "golden-v1"
        run_type = EvalRunType.LADDER
        stages = ["stage0", "stage7"]

    class _FakeDB:
        async def get(self, _model: Any, pk: Any) -> Any:
            return _FakeStdRun() if pk == "run-std" else None

    async def _none_std(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(ce, "get_eval_case_detail", _none_std)
    with pytest.raises(AppError) as std_exc:
        await ce.get_eval_run_case_detail_route(
            run_id="run-std",
            case_id="q01",
            stage="stage0",
            include_cross_scores=True,
            identity=None,  # type: ignore[arg-type]
            db=_FakeDB(),  # type: ignore[arg-type]
        )
    assert std_exc.value.code == ErrorCode.NOT_FOUND

    ragas_run = RagasEvalRun(
        run_id="20261206T010203Z",
        status="ok",
        endpoints=["retrieve", "research"],
        endpoints_summary=[
            {"endpoint": "retrieve", "summary": {"context_precision": 0.9}, "case_count": 1},
            {"endpoint": "research", "summary": {"context_precision": 0.95}, "case_count": 1},
        ],
    )

    async def _fake_get_ragas(_db: Any, _rid: str) -> RagasEvalRun:
        return ragas_run

    monkeypatch.setattr(ce, "get_ragas_run", _fake_get_ragas)
    monkeypatch.setattr(ce, "get_ragas_case_detail", _none_std)
    with pytest.raises(AppError) as ragas_exc:
        await ce.get_side_evidence_case_detail_route(
            run_id="20261206T010203Z",
            case_id="r01",
            endpoint="retrieve",
            include_cross_scores=True,
            include_excerpts=True,
            identity=None,  # type: ignore[arg-type]
            db=_FakeDB(),  # type: ignore[arg-type]
        )
    assert ragas_exc.value.code == ErrorCode.NOT_FOUND

    # RAGAS L0 默认 include_cases=False 不附带 cases；include_cases=True 兼容返回全量
    l0 = await ce.side_evidence_status(
        run_id="20261206T010203Z",
        include_cases=False,
        identity=None,  # type: ignore[arg-type]
        db=_FakeDB(),  # type: ignore[arg-type]
    )
    assert l0.data is not None
    assert l0.data["cases"] == []
    assert "cases" not in l0.data["endpoints_detail"][0]

    async def _fake_grouped(_db: Any, _rid: str) -> dict[str, list[dict[str, Any]]]:
        return {
            "retrieve": [{"id": "r01", "cp": 0.9}],
            "research": [{"id": "r01", "cp": 0.95}],
        }

    monkeypatch.setattr(ce, "list_all_ragas_cases_grouped", _fake_grouped)
    l0_compat = await ce.side_evidence_status(
        run_id="20261206T010203Z",
        include_cases=True,
        identity=None,  # type: ignore[arg-type]
        db=_FakeDB(),  # type: ignore[arg-type]
    )
    assert l0_compat.data is not None
    assert l0_compat.data["cases"] == [{"id": "r01", "cp": 0.95}]
    assert l0_compat.data["endpoints_detail"][0]["cases"] == [{"id": "r01", "cp": 0.9}]


@pytest.mark.asyncio
async def test_ragas_l2_inlines_only_case_chunk_excerpts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RAGAS L2 仅按当前单题涉及的 chunk_id 回表内联正文，且支持 include_cross_scores=false。"""

    ragas_run = RagasEvalRun(
        run_id="20261206T020304Z",
        status="ok",
        endpoints=["retrieve", "research"],
        endpoints_summary=[],
    )
    case_row = RagasEvalCase(
        run_id="20261206T020304Z",
        endpoint="retrieve",
        case_id="r01",
        case_order=0,
        type="factual",
        question="Q",
        cp=0.8,
        cr=0.9,
        faithfulness=0.95,
        answer_relevancy=0.85,
        detail_json={"retrieved_chunks": [{"chunk_id": "chk-1", "rank": 1}]},
    )
    queried_chunk_ids: list[list[str]] = []

    async def _fake_get_run(_db: Any, _rid: str) -> RagasEvalRun:
        return ragas_run

    async def _fake_get_case(_db: Any, _rid: str, _ep: str, _cid: str) -> RagasEvalCase:
        return case_row

    async def _fake_fetch_excerpts(
        _db: Any, cids: list[str], *, max_len: int = 600
    ) -> dict[str, str]:
        queried_chunk_ids.append(list(cids))
        return {"chk-1": "snippet-1"}

    monkeypatch.setattr(ce, "get_ragas_run", _fake_get_run)
    monkeypatch.setattr(ce, "get_ragas_case_detail", _fake_get_case)
    monkeypatch.setattr(ce, "_fetch_chunk_excerpts_by_ids", _fake_fetch_excerpts)

    resp = await ce.get_side_evidence_case_detail_route(
        run_id="20261206T020304Z",
        case_id="r01",
        endpoint="retrieve",
        include_cross_scores=False,
        include_excerpts=True,
        identity=None,  # type: ignore[arg-type]
        db=None,  # type: ignore[arg-type]
    )
    assert resp.data is not None
    assert resp.data["cross_endpoint_scores"] is None
    assert queried_chunk_ids == [["chk-1"]]
    assert resp.data["excerpts"] == {"chk-1": "snippet-1"}


@pytest.mark.asyncio
async def test_ragas_runner_writes_zero_files_when_out_dir_is_none(tmp_path: Path) -> None:
    """out_dir=None 时 RAGAS 运行器仅触发 PG 回调，不向磁盘写任何文件。"""

    class _Judge:
        model = "fake-judge"

        async def context_precision(self, **_: Any) -> float:
            return 0.8

        async def context_recall(self, **_: Any) -> float:
            return 0.9

    async def _ret(_q: str) -> list[str]:
        return ["ctx"]

    progress_events: list[dict[str, Any]] = []
    complete_events: list[dict[str, Any]] = []

    async def _on_prog(ev: dict[str, Any]) -> None:
        progress_events.append(ev)

    async def _on_done(ev: dict[str, Any]) -> None:
        complete_events.append(ev)

    res = await run_multi_endpoint_side_evidence(
        cases=[{"id": "c1", "type": "factual", "question": "Q?", "reference": "A."}],
        judge=_Judge(),
        retrievers={"retrieve": _ret},
        endpoints=["retrieve"],
        out_dir=None,
        run_id="20261206T030405Z",
        on_progress=_on_prog,
        on_complete=_on_done,
    )
    assert res["status"] == "ok"
    assert any(ev.get("completed_case") is not None for ev in progress_events)
    assert len(complete_events) == 1
    assert "# 语义评测报告 · 20261206T030405Z" in complete_events[0]["report_markdown"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_backfill_dry_run_counts_standard_and_ragas_disk_runs(tmp_path: Path) -> None:
    """backfill-db dry-run 准确统计标准与 RAGAS 磁盘跑批条数。"""

    sub_dir = tmp_path / "subsystem"
    (sub_dir / "20261205T173237Z-demo" / "stage0").mkdir(parents=True)
    (sub_dir / "20261205T173237Z-demo" / "stage0" / "results.json").write_text(
        json.dumps({"dataset_id": "golden-v1", "cases": [{"id": "q1"}, {"id": "q2"}]}),
        encoding="utf-8",
    )
    ragas_dir = tmp_path / "side-evidence"
    (ragas_dir / "20261205T201825Z").mkdir(parents=True)
    (ragas_dir / "20261205T201825Z" / "status.json").write_text(
        json.dumps({"status": "ok", "endpoints": ["retrieve"]}), encoding="utf-8"
    )
    (ragas_dir / "20261205T201825Z" / "results.json").write_text(
        json.dumps(
            {
                "summary": {"context_precision": 0.9},
                "endpoints_detail": [
                    {
                        "endpoint": "retrieve",
                        "summary": {"count": 2},
                        "cases": [{"id": "r1"}, {"id": "r2"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    class _FakeDB:
        async def get(self, model: Any, pk: Any) -> Any:
            if model.__name__ == "EvalRun" and pk == "20261205T173237Z-demo":
                return SimpleNamespace(id=pk, dataset_id="golden-v1")
            return None

    report = await backfill_eval_runs_to_db(
        _FakeDB(),  # type: ignore[arg-type]
        subsystem_dir=sub_dir,
        ragas_dir=ragas_dir,
        dry_run=True,
    )
    assert report.standard_runs == 1
    assert report.standard_cases_disk == 2
    assert report.ragas_runs == 1
    assert report.ragas_cases_disk == 2
    assert report.mismatches == []


def test_cli_export_json_defaults_false_and_resume_restores_from_summary_metrics() -> None:
    """CLI 默认不写磁盘 JSON（仅 --export-json 导出）；backfill-db 参数与续跑恢复正常。"""

    parser = build_parser()
    a_stage = parser.parse_args(["run-stage", "--stage", "stage0"])
    assert a_stage.export_json is False
    a_ladder = parser.parse_args(["run-ladder", "--select", "0-1", "--export-json"])
    assert a_ladder.export_json is True
    a_bf = parser.parse_args(["backfill-db", "--dry-run", "--include-orphan-standard"])
    assert a_bf.dry_run is True
    assert a_bf.include_orphan_standard is True

    restored = _stage_result_from_detail_dict(
        {
            "stage": "stage5",
            "summary": {"k": 5, "count": 10, "total_cases": 10, "ranking": {"mrr": 0.85}},
            "operational": {"aborted": False, "p50_ms": 120.0},
        },
        dataset_id="golden-v1",
    )
    assert restored is not None
    assert restored.stage == "stage5"
    assert restored.summary.mrr == 0.85
    assert compact_endpoints_summary(
        [{"endpoint": "research", "summary": {"count": 2}, "cases": [{"id": "1"}, {"id": "2"}]}]
    ) == [{"endpoint": "research", "summary": {"count": 2}, "case_count": 2}]
