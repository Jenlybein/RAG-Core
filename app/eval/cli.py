"""app/eval 离线命令行入口：数据集校准、校验与纯内存算分（零 PG/ES/LLM 依赖）。"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.eval.dataset import (
    calibrate_questions_payload,
    load_corpus,
    load_dataset,
    validate_dataset,
)
from app.eval.scoring import EvalCase, RetrievedChunk, score_cases

DEFAULT_QUESTIONS_PATH = Path("eval/questions.json")
DEFAULT_CORPUS_DIR = Path("eval/corpus")


def _parse_chunk(raw: dict[str, Any]) -> RetrievedChunk:
    parent_raw = raw.get("parent_span")
    parent_span: tuple[int, int] | None = None
    if isinstance(parent_raw, (list, tuple)) and len(parent_raw) == 2:
        parent_span = (int(parent_raw[0]), int(parent_raw[1]))
    start = raw.get("start")
    end = raw.get("end")
    return RetrievedChunk(
        chunk_id=str(raw["chunk_id"]),
        document=str(raw["document"]),
        text=str(raw.get("text") or ""),
        start=int(start) if start is not None else None,
        end=int(end) if end is not None else None,
        chunk_type=str(raw.get("chunk_type") or "text"),
        parent_span=parent_span,
        heading_path=str(raw.get("heading_path") or ""),
    )


def _cmd_validate(args: argparse.Namespace) -> int:
    payload = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    corpus = load_corpus(Path(args.corpus))
    report = validate_dataset(payload, corpus)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.ok else 1


def _cmd_calibrate(args: argparse.Namespace) -> int:
    questions_path = Path(args.questions)
    payload = json.loads(questions_path.read_text(encoding="utf-8"))
    corpus = load_corpus(Path(args.corpus))
    calibrated = calibrate_questions_payload(payload, corpus)
    report = validate_dataset(calibrated, corpus)
    if args.write:
        questions_path.write_text(
            json.dumps(calibrated, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.ok else 1


def _cmd_score(args: argparse.Namespace) -> int:
    dataset = load_dataset(Path(args.questions), Path(args.corpus))
    raw_results = json.loads(Path(args.input).read_text(encoding="utf-8"))
    by_qid: dict[str, list[dict[str, Any]]] = (
        raw_results["cases"]
        if isinstance(raw_results, dict) and "cases" in raw_results
        else raw_results
    )
    cases = [
        EvalCase(
            id=q.id,
            type=q.type,
            relevant=q.relevant,
            trap=q.trap,
            returned=tuple(_parse_chunk(c) for c in by_qid.get(q.id, [])),
        )
        for q in dataset.questions
    ]
    k = args.k if args.k is not None else dataset.k
    summary = score_cases(cases, k=k, min_overlap=args.min_overlap)
    print(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.eval", description="RAG-Core 离线评测工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="校验评测集结构与原文字符区间")
    p_val.add_argument("--questions", default=str(DEFAULT_QUESTIONS_PATH))
    p_val.add_argument("--corpus", default=str(DEFAULT_CORPUS_DIR))
    p_val.set_defaults(func=_cmd_validate)

    p_cal = sub.add_parser("calibrate", help="从 (document, heading_path) 自动派生并补齐字符区间")
    p_cal.add_argument("--questions", default=str(DEFAULT_QUESTIONS_PATH))
    p_cal.add_argument("--corpus", default=str(DEFAULT_CORPUS_DIR))
    p_cal.add_argument("--write", action="store_true", help="写回 questions.json")
    p_cal.set_defaults(func=_cmd_calibrate)

    p_score = sub.add_parser("score", help="基于离线检索返回 JSON 计算跨粒度指标")
    p_score.add_argument("--questions", default=str(DEFAULT_QUESTIONS_PATH))
    p_score.add_argument("--corpus", default=str(DEFAULT_CORPUS_DIR))
    p_score.add_argument("--input", required=True, help="检索返回结果 JSON 路径")
    p_score.add_argument("--k", type=int, default=None)
    p_score.add_argument("--min-overlap", type=float, default=0.3)
    p_score.set_defaults(func=_cmd_score)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))
