"""切块策略对比薄入口：委托 `app.eval.cli` 执行 Stage 0（固定切块）vs Stage 1（结构化切块）。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eval_chunking",
        description="切块策略对比（Stage 0 vs Stage 1），委托 app.eval 执行。",
    )
    parser.add_argument("--questions", default="eval/questions.json")
    parser.add_argument("--corpus", default="eval/corpus")
    parser.add_argument("--dataset-id", default="default")
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--rebuild", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    from app.eval.cli import main as eval_cli_main

    args = build_parser().parse_args(list(argv) if argv is not None else None)
    forwarded = [
        "run-ladder",
        "--select",
        "stage0,stage1",
        "--questions",
        args.questions,
        "--corpus",
        args.corpus,
        "--dataset-id",
        args.dataset_id,
    ]
    if args.output_dir:
        forwarded.extend(["--output-dir", args.output_dir])
    if args.rebuild:
        forwarded.append("--rebuild")
    return int(eval_cli_main(forwarded))


if __name__ == "__main__":
    raise SystemExit(main())
