"""项目内独立评测子系统（ADR-0037 / ADR-0038）。"""

from __future__ import annotations

from app.eval.dataset import (
    EvalDataset,
    EvalQuestion,
    ValidationReport,
    calibrate_questions_payload,
    compute_corpus_hash,
    derive_heading_spans,
    load_corpus,
    load_dataset,
    validate_dataset,
)
from app.eval.scoring import (
    EXCLUDED_QUESTION_TYPES,
    AnswerUnit,
    CaseScore,
    CharSpan,
    EvalCase,
    RetrievedChunk,
    ScoreSummary,
    chunk_matches_unit,
    score_case,
    score_cases,
    span_overlap_ratio,
)

__all__ = [
    "EXCLUDED_QUESTION_TYPES",
    "AnswerUnit",
    "CaseScore",
    "CharSpan",
    "EvalCase",
    "EvalDataset",
    "EvalQuestion",
    "RetrievedChunk",
    "ScoreSummary",
    "ValidationReport",
    "calibrate_questions_payload",
    "chunk_matches_unit",
    "compute_corpus_hash",
    "derive_heading_spans",
    "load_corpus",
    "load_dataset",
    "score_case",
    "score_cases",
    "span_overlap_ratio",
    "validate_dataset",
]
