"""#244：key_policies 新增独立查询分解参数迁移的结构验收。

不连真库：把 op 换成记录器，验证链头衔接 a7c3d9e1f4b2、升级加两列（NOT NULL +
server_default="4"/"3"）、降级对称删两列。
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
SLUG = "c9e4f2a8b1d5_add_key_policy_decompose_params"
REVISION = "c9e4f2a8b1d5"
PREVIOUS = "a7c3d9e1f4b2"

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
    spec = importlib.util.spec_from_file_location(f"t244_{REVISION}", path)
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
    assert len(heads) == 1
    assert REVISION in revisions
    module = _load()
    assert module.revision == REVISION
    assert module.down_revision == PREVIOUS


def test_upgrade_adds_decompose_columns_with_non_null_server_defaults() -> None:
    module = _load()
    rec = _Recorder()
    module.op = rec
    module.upgrade()

    assert len(rec.added) == 2
    by_name = {column.name: (table, column) for table, column in rec.added}
    assert set(by_name) == {"decompose_max_sub_queries", "decompose_per_sub_top_k"}

    table_max, col_max = by_name["decompose_max_sub_queries"]
    assert table_max == "key_policies"
    assert isinstance(col_max.type, sa.Integer)
    assert col_max.nullable is False
    assert col_max.server_default is not None
    assert str(col_max.server_default.arg) == "4"

    table_top_k, col_top_k = by_name["decompose_per_sub_top_k"]
    assert table_top_k == "key_policies"
    assert isinstance(col_top_k.type, sa.Integer)
    assert col_top_k.nullable is False
    assert col_top_k.server_default is not None
    assert str(col_top_k.server_default.arg) == "3"


def test_downgrade_drops_both_decompose_columns() -> None:
    module = _load()
    rec = _Recorder()
    module.op = rec
    module.downgrade()

    assert set(rec.dropped) == {
        ("key_policies", "decompose_max_sub_queries"),
        ("key_policies", "decompose_per_sub_top_k"),
    }
