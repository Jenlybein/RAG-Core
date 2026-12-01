"""app/eval 离线命令行入口：数据集校准、校验与纯内存算分（零 PG/ES/LLM 依赖）。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.eval.budget import (
    BudgetExceededError,
    BudgetThresholds,
    estimate_ladder_budget,
)
from app.eval.dataset import (
    calibrate_questions_payload,
    load_corpus,
    load_dataset,
    validate_dataset,
)
from app.eval.integrity import (
    HARD_ASSETS_MANIFEST_REL,
    check_hard_assets,
    render_hard_assets_manifest,
)
from app.eval.ladder import ALL_STAGES, parse_stage_selection, run_ladder
from app.eval.registry import get_builtin_dataset
from app.eval.runner import run_stage
from app.eval.scoring import EvalCase, RetrievedChunk, score_cases
from app.eval.suite_r import load_suite_r_cases, run_suite_r
from app.services.eval_manifest import REPO_ROOT

DEFAULT_QUESTIONS_PATH = Path("eval/questions.json")
DEFAULT_CORPUS_DIR = Path("eval/corpus")
DEFAULT_REFS_QUESTIONS_PATH = Path("eval/refs-questions.json")
DEFAULT_REFS_CORPUS_DIR = Path("eval/corpus-refs")


def _resolve_cli_paths(
    dataset_id: str | None,
    questions: str | None,
    corpus: str | None,
    *,
    suite_r: bool = False,
) -> tuple[Path, Path]:
    """按 ``--dataset-id`` 优先从只读内置注册表解析题库与语料路径，显式参数始终覆盖默认值。"""
    spec = get_builtin_dataset(dataset_id) if dataset_id else None
    use_refs_fallback = suite_r and (spec is None or spec.suite_r_cases_path is None)

    if questions is not None:
        q_path = Path(questions)
    elif spec is not None and not use_refs_fallback:
        q_path = spec.suite_r_cases_path if suite_r else spec.questions_path  # type: ignore[assignment]
    else:
        q_path = DEFAULT_REFS_QUESTIONS_PATH if suite_r else DEFAULT_QUESTIONS_PATH

    if corpus is not None:
        c_dir = Path(corpus)
    elif spec is not None and not use_refs_fallback:
        c_dir = spec.corpus_dir
    else:
        c_dir = DEFAULT_REFS_CORPUS_DIR if suite_r else DEFAULT_CORPUS_DIR

    return q_path, c_dir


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
    questions_path, corpus_dir = _resolve_cli_paths(args.dataset_id, args.questions, args.corpus)
    payload = json.loads(questions_path.read_text(encoding="utf-8"))
    corpus = load_corpus(corpus_dir)
    report = validate_dataset(payload, corpus)
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.ok else 1


def _cmd_calibrate(args: argparse.Namespace) -> int:
    questions_path, corpus_dir = _resolve_cli_paths(args.dataset_id, args.questions, args.corpus)
    payload = json.loads(questions_path.read_text(encoding="utf-8"))
    corpus = load_corpus(corpus_dir)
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
    questions_path, corpus_dir = _resolve_cli_paths(args.dataset_id, args.questions, args.corpus)
    dataset = load_dataset(questions_path, corpus_dir)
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
            slice=q.slice,
        )
        for q in dataset.questions
    ]
    k = args.k if args.k is not None else dataset.k
    summary = score_cases(cases, k=k, min_overlap=args.min_overlap)
    print(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _wire_eval_runtime() -> None:
    """加载控制台运行时配置并注入数据库模型角色解析器（与 Worker 保持一致）。"""
    from app.providers.llm import set_role_resolver
    from app.services import model_config_service, runtime_settings

    runtime_settings.ensure_runtime_overrides()
    set_role_resolver(model_config_service.role_endpoint)


async def _run_stage_async(args: argparse.Namespace) -> int:
    from app.db.session_factory import async_session_factory

    _wire_eval_runtime()

    questions_path, corpus_dir = _resolve_cli_paths(args.dataset_id, args.questions, args.corpus)
    corpus = load_corpus(corpus_dir)
    dataset = load_dataset(questions_path, corpus=corpus)
    if args.output_dir:
        out_dir = Path(args.output_dir)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path("eval/reports") / f"{args.dataset_id}_{args.stage}_{stamp}"

    factory = async_session_factory()
    async with factory() as db:
        result = await run_stage(
            args.stage,
            dataset,
            corpus,
            dataset_id=args.dataset_id,
            top_k=args.top_k,
            min_overlap=args.min_overlap,
            rebuild=bool(args.rebuild),
            output_dir=out_dir,
            db=db,
        )

    print(
        json.dumps(
            {
                "stage": result.stage,
                "stage_name": result.stage_name,
                "dataset_id": result.dataset_id,
                "split_strategy": result.split_strategy,
                "output_dir": str(out_dir),
                "reused_index": (
                    result.prepared_scope.reused if result.prepared_scope is not None else False
                ),
                "indexed_docs": (
                    result.prepared_scope.indexed_docs if result.prepared_scope is not None else 0
                ),
                "summary": result.summary.to_dict(),
                "operational": result.operational,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_run_stage(args: argparse.Namespace) -> int:
    return int(asyncio.run(_run_stage_async(args)))


def _build_thresholds(args: argparse.Namespace) -> BudgetThresholds:
    defaults = BudgetThresholds()
    return BudgetThresholds(
        max_total_calls=args.max_calls if args.max_calls is not None else defaults.max_total_calls,
        max_llm_calls=args.max_llm_calls
        if args.max_llm_calls is not None
        else defaults.max_llm_calls,
        max_estimated_cost_usd=(
            args.max_cost_usd if args.max_cost_usd is not None else defaults.max_estimated_cost_usd
        ),
    )


def _cmd_estimate(args: argparse.Namespace) -> int:
    stages = parse_stage_selection(args.select)
    if args.question_count is not None:
        question_count = args.question_count
    else:
        questions_path, corpus_dir = _resolve_cli_paths(
            args.dataset_id, args.questions, args.corpus
        )
        dataset = load_dataset(questions_path, corpus_dir)
        question_count = len(dataset.questions)
    estimate = estimate_ladder_budget(
        stages,
        question_count=question_count,
        avg_sub_queries=args.avg_sub_queries,
        thresholds=_build_thresholds(args),
    )
    print(json.dumps(estimate.to_dict(), ensure_ascii=False, indent=2))
    return 0


async def _run_ladder_async(args: argparse.Namespace) -> int:
    from app.db.session_factory import async_session_factory

    _wire_eval_runtime()

    questions_path, corpus_dir = _resolve_cli_paths(args.dataset_id, args.questions, args.corpus)
    corpus = load_corpus(corpus_dir)
    dataset = load_dataset(questions_path, corpus=corpus)
    if args.output_dir:
        out_dir = Path(args.output_dir)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path("eval/reports") / f"{args.dataset_id}_ladder_{stamp}"

    factory = async_session_factory()
    async with factory() as db:
        result = await run_ladder(
            dataset,
            corpus,
            select=args.select,
            dataset_id=args.dataset_id,
            top_k=args.top_k,
            min_overlap=args.min_overlap,
            rebuild=bool(args.rebuild),
            output_dir=out_dir,
            confirm_budget=bool(args.confirm_budget),
            avg_sub_queries=args.avg_sub_queries,
            thresholds=_build_thresholds(args),
            db=db,
        )

    print(
        json.dumps(
            {
                "dataset_id": result.dataset_id,
                "corpus_hash": result.corpus_hash,
                "stages": list(result.stages),
                "output_dir": str(out_dir),
                "small2big_delta": result.small2big_delta,
                "budget_estimate": result.budget_estimate.to_dict(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_run_ladder(args: argparse.Namespace) -> int:
    try:
        return int(asyncio.run(_run_ladder_async(args)))
    except BudgetExceededError as exc:
        print(
            json.dumps(
                {
                    "error": "budget_exceeded",
                    "message": str(exc),
                    "estimate": exc.estimate.to_dict(),
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 2


async def _run_suite_r_async(args: argparse.Namespace) -> int:
    if not args.dry_run:
        _wire_eval_runtime()
    conditions = tuple(c.strip().upper() for c in str(args.conditions).split(",") if c.strip())
    questions_path, corpus_dir = _resolve_cli_paths(
        args.dataset_id, args.questions, args.corpus, suite_r=True
    )
    cases, corpus = load_suite_r_cases(
        questions_path,
        corpus_dir,
        conditions=conditions,
    )
    if args.output_dir:
        out_dir = Path(args.output_dir)
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path("eval/reports") / f"{args.dataset_id}_suite_r_{stamp}"

    result = await run_suite_r(
        cases,
        corpus,
        dataset_id=args.dataset_id,
        conditions=conditions,
        output_dir=out_dir,
        dry_run=bool(args.dry_run),
    )
    print(
        json.dumps(
            {
                "suite": result.suite,
                "dataset_id": result.dataset_id,
                "conditions": list(result.conditions),
                "output_dir": str(out_dir),
                "summary": result.summary.to_dict(),
                "operational": result.operational,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def _cmd_run_suite_r(args: argparse.Namespace) -> int:
    return int(asyncio.run(_run_suite_r_async(args)))


def _cmd_check_hard_assets(args: argparse.Namespace) -> int:
    root = Path(args.root) if args.root else None
    manifest = Path(args.manifest) if args.manifest else None
    result = check_hard_assets(root=root, manifest_path=manifest)
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.ok else 1


def _cmd_freeze_hard_assets(args: argparse.Namespace) -> int:
    root = Path(args.root) if args.root else None
    manifest_payload = render_hard_assets_manifest(root=root)
    text = json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n"
    if not args.write:
        print(text)
        return 0
    target = (
        Path(args.manifest) if args.manifest else ((root or REPO_ROOT) / HARD_ASSETS_MANIFEST_REL)
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    print(
        json.dumps(
            {"written": str(target), "files": len(manifest_payload["files"])},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.eval", description="RAG-Core 离线评测工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="校验评测集结构与原文字符区间")
    p_val.add_argument("--dataset-id", default=None)
    p_val.add_argument("--questions", default=None)
    p_val.add_argument("--corpus", default=None)
    p_val.set_defaults(func=_cmd_validate)

    p_cal = sub.add_parser("calibrate", help="从 (document, heading_path) 自动派生并补齐字符区间")
    p_cal.add_argument("--dataset-id", default=None)
    p_cal.add_argument("--questions", default=None)
    p_cal.add_argument("--corpus", default=None)
    p_cal.add_argument("--write", action="store_true", help="写回 questions.json")
    p_cal.set_defaults(func=_cmd_calibrate)

    p_score = sub.add_parser("score", help="基于离线检索返回 JSON 计算跨粒度指标")
    p_score.add_argument("--dataset-id", default=None)
    p_score.add_argument("--questions", default=None)
    p_score.add_argument("--corpus", default=None)
    p_score.add_argument("--input", required=True, help="检索返回结果 JSON 路径")
    p_score.add_argument("--k", type=int, default=None)
    p_score.add_argument("--min-overlap", type=float, default=0.3)
    p_score.set_defaults(func=_cmd_score)

    p_run = sub.add_parser("run-stage", help="执行单阶段真实端到端评测（stage0 ~ stage7）")
    p_run.add_argument("--stage", required=True, choices=list(ALL_STAGES))
    p_run.add_argument("--dataset-id", default="default")
    p_run.add_argument("--questions", default=None)
    p_run.add_argument("--corpus", default=None)
    p_run.add_argument("--output-dir", default=None)
    p_run.add_argument("--rebuild", action="store_true", help="强制重建隔离知识库与索引")
    p_run.add_argument("--top-k", type=int, default=None)
    p_run.add_argument("--min-overlap", type=float, default=0.3)
    p_run.set_defaults(func=_cmd_run_stage)

    p_est = sub.add_parser("estimate", help="跑前预估阶梯模型调用次数与费用")
    p_est.add_argument(
        "--select", default="all", help="阶段选择（如 all、stage0,stage3,stage4、0-7）"
    )
    p_est.add_argument("--dataset-id", default=None)
    p_est.add_argument("--questions", default=None)
    p_est.add_argument("--corpus", default=None)
    p_est.add_argument("--question-count", type=int, default=None)
    p_est.add_argument("--avg-sub-queries", type=int, default=3)
    p_est.add_argument("--max-calls", type=int, default=None)
    p_est.add_argument("--max-llm-calls", type=int, default=None)
    p_est.add_argument("--max-cost-usd", type=float, default=None)
    p_est.set_defaults(func=_cmd_estimate)

    p_ladder = sub.add_parser("run-ladder", help="执行渐进式阶段阶梯（Stage 0 ~ Stage 7）")
    p_ladder.add_argument(
        "--select", default="all", help="阶段选择（如 all、stage0,stage3,stage4、0-7）"
    )
    p_ladder.add_argument("--dataset-id", default="default")
    p_ladder.add_argument("--questions", default=None)
    p_ladder.add_argument("--corpus", default=None)
    p_ladder.add_argument("--output-dir", default=None)
    p_ladder.add_argument("--rebuild", action="store_true", help="强制重建隔离知识库与索引")
    p_ladder.add_argument("--top-k", type=int, default=None)
    p_ladder.add_argument("--min-overlap", type=float, default=0.3)
    p_ladder.add_argument(
        "--confirm-budget", action="store_true", help="显式确认超出预算阈值后继续执行"
    )
    p_ladder.add_argument("--avg-sub-queries", type=int, default=3)
    p_ladder.add_argument("--max-calls", type=int, default=None)
    p_ladder.add_argument("--max-llm-calls", type=int, default=None)
    p_ladder.add_argument("--max-cost-usd", type=float, default=None)
    p_ladder.set_defaults(func=_cmd_run_ladder)

    p_suite_r = sub.add_parser("run-suite-r", help="执行受控 Research 缺口评测套件（Suite R）")
    p_suite_r.add_argument("--dataset-id", default="suite_r")
    p_suite_r.add_argument("--questions", default=None)
    p_suite_r.add_argument("--corpus", default=None)
    p_suite_r.add_argument("--conditions", default="A,B,C", help="评测条件（如 A,B,C）")
    p_suite_r.add_argument("--output-dir", default=None)
    p_suite_r.add_argument("--dry-run", action="store_true", help="离线空跑（零 LLM 调用）")
    p_suite_r.set_defaults(func=_cmd_run_suite_r)

    p_check_hard = sub.add_parser(
        "check-hard-assets", help="校验 hard-distractor-v1 语料与题库独立 SHA-256 资产清单"
    )
    p_check_hard.add_argument("--root", default=None)
    p_check_hard.add_argument("--manifest", default=None)
    p_check_hard.set_defaults(func=_cmd_check_hard_assets)

    p_freeze_hard = sub.add_parser(
        "freeze-hard-assets", help="生成/写入 hard-distractor-v1 独立 SHA-256 资产清单"
    )
    p_freeze_hard.add_argument("--root", default=None)
    p_freeze_hard.add_argument("--manifest", default=None)
    p_freeze_hard.add_argument(
        "--write", action="store_true", help="写入 eval/hard-assets.sha256.json"
    )
    p_freeze_hard.set_defaults(func=_cmd_freeze_hard_assets)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))
