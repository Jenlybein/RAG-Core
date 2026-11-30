"""旧评测脚本薄封装委托到 app.eval 的行为测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest


def test_eval_chunking_delegates_to_app_eval_ladder(monkeypatch: pytest.MonkeyPatch) -> None:
    """eval_chunking.main 委托给 app.eval.cli.main run-ladder (stage0,stage1)。"""
    from scripts import eval_chunking

    captured: list[list[str]] = []

    def fake_cli_main(argv: list[str]) -> int:
        captured.append(list(argv))
        return 0

    monkeypatch.setattr("app.eval.cli.main", fake_cli_main)
    rc = eval_chunking.main(["--questions", "q.json", "--corpus", "c_dir", "--rebuild"])
    assert rc == 0
    assert len(captured) == 1
    assert captured[0][:4] == ["run-ladder", "--select", "stage0,stage1", "--questions"]
    assert "q.json" in captured[0]
    assert "c_dir" in captured[0]
    assert "--rebuild" in captured[0]


def test_eval_runner_run_stage_delegates_to_app_eval(monkeypatch: pytest.MonkeyPatch) -> None:
    """eval_runner.main run --stage 委托给 app.eval.cli.main run-stage。"""
    from scripts import eval_runner

    captured: list[list[str]] = []

    def fake_cli_main(argv: list[str]) -> int:
        captured.append(list(argv))
        return 0

    monkeypatch.setattr("app.eval.cli.main", fake_cli_main)
    rc = eval_runner.main(["run", "--stage", "stage1", "--reuse"])
    assert rc == 0
    assert captured == [["run-stage", "--stage", "stage1"]]


def test_eval_retrieval_delegates_stage_and_index_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """eval_retrieval 复用 app.eval.isolation 索引守卫，且 --stage 委托给 app.eval.cli.main。"""
    from scripts import eval_retrieval

    with pytest.raises(SystemExit):
        eval_retrieval._assert_eval_index("prod_chunks")

    captured: list[list[str]] = []

    def fake_cli_main(argv: list[str]) -> int:
        captured.append(list(argv))
        return 0

    monkeypatch.setattr("app.eval.cli.main", fake_cli_main)
    rc = eval_retrieval.main(["--stage", "stage2"])
    assert rc == 0
    assert captured == [["run-stage", "--stage", "stage2"]]


def test_eval_t165_and_t167_delegate_suite_r_to_app_eval(monkeypatch: pytest.MonkeyPatch) -> None:
    """eval_t165_coverage 与 eval_t167_gap_gate 支持委托 app.eval.cli.main run-suite-r。"""
    from scripts import eval_t165_coverage, eval_t167_gap_gate

    captured: list[list[str]] = []

    def fake_cli_main(argv: list[str]) -> int:
        captured.append(list(argv))
        return 0

    monkeypatch.setattr("app.eval.cli.main", fake_cli_main)

    rc1 = eval_t165_coverage.main(["run", "--suite-r", "--groups", "A", "B"])
    assert rc1 == 0
    assert captured[-1][:3] == ["run-suite-r", "--conditions", "A,B"]

    rc2 = eval_t167_gap_gate.main(["suite-r", "--dry-run"])
    assert rc2 == 0
    assert captured[-1] == ["run-suite-r", "--dry-run"]
