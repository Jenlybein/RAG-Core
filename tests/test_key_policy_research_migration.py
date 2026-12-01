"""#267 (T4)：key_policies 新增受控 Research 独立预算参数迁移的结构验收。

不连真库：把 op 换成记录器，验证链头衔接 c9e4f2a8b1d5、升级加六列（NOT NULL +
合理 server_default）、降级对称删六列。
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import sqlalchemy as sa

VERSIONS = Path(__file__).resolve().parents[1] / "migrations" / "versions"
SLUG = "d1a6e9c4f3b7_add_key_policy_research_limits"
REVISION = "d1a6e9c4f3b7"
PREVIOUS = "c9e4f2a8b1d5"

EXPECTED_COLUMNS: dict[str, str] = {
    "research_max_points": "5",
    "research_max_first_round_queries": "4",
    "research_max_followup_rounds": "2",
    "research_max_followup_queries": "2",
    "research_max_model_calls": "5",
    "research_stage_budget_seconds": "90",
}

_REV = re.compile(r'^revision(?::\s*str)?\s*=\s*[\'"]([^\'"]+)[\'"]', re.M)
_DOWN = re.compile(r"^down_revision(?::\s*[^=]+)?\s*=\s*(.+)$", re.M)


class _Recorder:
    def __init__(self) -> None:
        self.added: list[tuple[str, sa.Column[Any]]] = []
        self.dropped: list[tuple[str, str]] = []

    def add_column(self, table: str, column: sa.Column[Any]) -> None:
        self.added.append((table, column))

    def drop_column(self, table: str, column: str, **_kwargs: Any) -> None:
        self.dropped.append((table, column))

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"迁移不该用到 op.{name}")


def _load() -> ModuleType:
    path = VERSIONS / f"{SLUG}.py"
    spec = importlib.util.spec_from_file_location(f"t267_{REVISION}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_migration_chains_onto_previous_head_with_single_head() -> None:
    revisions: dict[str, str] = {}
    downs: set[str] = set()
    for path in VERSIONS.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        rev = _REV.search(text)
        down = _DOWN.search(text)
        if rev:
            revisions[rev.group(1)] = path.name
        if down and not down.group(1).strip().startswith("None"):
            value = re.search(r'[\'"]([^\'"]+)[\'"]', down.group(1))
            if value:
                downs.add(value.group(1))

    heads = set(revisions) - downs
    assert heads == {REVISION}
    module = _load()
    assert module.revision == REVISION
    assert module.down_revision == PREVIOUS


def test_upgrade_adds_six_research_columns_with_non_null_server_defaults() -> None:
    module = _load()
    rec = _Recorder()
    module.op = rec
    module.upgrade()

    assert len(rec.added) == len(EXPECTED_COLUMNS)
    by_name = {column.name: (table, column) for table, column in rec.added}
    assert set(by_name) == set(EXPECTED_COLUMNS)

    for column_name, expected_default in EXPECTED_COLUMNS.items():
        table, column = by_name[column_name]
        assert table == "key_policies"
        assert isinstance(column.type, sa.Integer)
        assert column.nullable is False
        assert column.server_default is not None
        assert str(column.server_default.arg) == expected_default


def test_downgrade_drops_all_six_research_columns() -> None:
    module = _load()
    rec = _Recorder()
    module.op = rec
    module.downgrade()

    assert set(rec.dropped) == {("key_policies", name) for name in EXPECTED_COLUMNS}
