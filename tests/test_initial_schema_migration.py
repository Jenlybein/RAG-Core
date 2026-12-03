"""初始基线迁移（``0001_initial_schema``）离线守卫。

上线前将 51 份历史增量迁移压缩为单一初始基线迁移后，用本文件统一钉死四件事：

1. **图结构**：``migrations/versions`` 保持单根（``down_revision = None``）、单头，
   且初始基线版本号为 ``0001_initial_schema``；
2. **与 ORM 1:1 对账**：``upgrade()`` 建出的表清单、每张表的列集合与可空性、以及全部索引
   （含 ``documents`` 上的两条 PostgreSQL 部分索引）必须与 ``Base.metadata`` 逐项一致；
3. **升降对称**：``downgrade()`` 必须把 ``upgrade()`` 建出的每一张表和每一条索引对称删净，
   且仅在 PostgreSQL 上执行 ``CREATE EXTENSION IF NOT EXISTS vector``；
4. **离线 SQL 渲染**：``alembic upgrade head --sql`` 与 ``alembic downgrade 0001_initial_schema:base --sql``
   均可离线渲染出完整 PostgreSQL DDL（含 ``VECTOR(1536)`` 与部分索引 ``WHERE`` 条件）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

import app.models  # noqa: F401 - 确保全部 18 张 ORM 表注册进 Base.metadata
from app.db.base import Base

REPO_ROOT = Path(__file__).resolve().parent.parent
ALEMBIC_INI = REPO_ROOT / "alembic.ini"
VERSIONS_DIR = REPO_ROOT / "migrations" / "versions"
BASELINE_REVISION = "0001_initial_schema"
BASELINE_FILE = VERSIONS_DIR / f"{BASELINE_REVISION}.py"


class _RecordingOp:
    """记录 ``upgrade()`` / ``downgrade()`` 全部 DDL 调用的轻量替身。"""

    def __init__(self, dialect_name: str = "postgresql") -> None:
        self._bind = SimpleNamespace(dialect=SimpleNamespace(name=dialect_name))
        self.executed: list[str] = []
        self.created_tables: dict[str, list[sa.Column[Any]]] = {}
        self.created_indexes: dict[tuple[str, str], dict[str, Any]] = {}
        self.dropped_tables: list[str] = []
        self.dropped_indexes: list[tuple[str, str]] = []

    def get_bind(self) -> Any:
        return self._bind

    def f(self, name: str) -> str:
        return name

    def execute(self, statement: Any) -> None:
        self.executed.append(str(statement))

    def create_table(self, table_name: str, *columns_and_constraints: Any, **_kwargs: Any) -> None:
        assert table_name not in self.created_tables, f"重复建表: {table_name}"
        columns = [item for item in columns_and_constraints if isinstance(item, sa.Column)]
        self.created_tables[table_name] = columns

    def drop_table(self, table_name: str, **_kwargs: Any) -> None:
        self.dropped_tables.append(table_name)

    def add_column(self, table_name: str, column: sa.Column[Any], **_kwargs: Any) -> None:
        assert table_name in self.created_tables, f"向不存在的表加列: {table_name}"
        existing = {col.name for col in self.created_tables[table_name]}
        assert column.name not in existing, f"重复加列: {table_name}.{column.name}"
        self.created_tables[table_name].append(column)

    def drop_column(self, table_name: str, column_name: str, **_kwargs: Any) -> None:
        assert table_name in self.created_tables, f"从不存在的表删列: {table_name}"
        cols = self.created_tables[table_name]
        remaining = [col for col in cols if col.name != column_name]
        assert len(remaining) == len(cols) - 1, f"删除不存在的列: {table_name}.{column_name}"
        self.created_tables[table_name] = remaining

    def create_index(
        self,
        index_name: str,
        table_name: str,
        columns: list[str],
        *,
        unique: bool = False,
        **kwargs: Any,
    ) -> None:
        key = (table_name, index_name)
        assert key not in self.created_indexes, f"重复建索引: {key}"
        self.created_indexes[key] = {
            "columns": list(columns),
            "unique": unique,
            "postgresql_where": kwargs.get("postgresql_where"),
        }

    def drop_index(self, index_name: str, *, table_name: str, **_kwargs: Any) -> None:
        self.dropped_indexes.append((table_name, index_name))


def _load_revision_module(path: Path, recorder: _RecordingOp) -> ModuleType:
    assert path.is_file(), f"缺少迁移文件: {path}"
    module_name = f"_test_migration_{path.stem}_{recorder._bind.dialect.name}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(module_name, None)
    module.op = recorder
    return module


def _load_baseline_module(dialect_name: str = "postgresql") -> tuple[ModuleType, _RecordingOp]:
    recorder = _RecordingOp(dialect_name=dialect_name)
    module = _load_revision_module(BASELINE_FILE, recorder)
    return module, recorder


def _load_migration_chain(
    dialect_name: str = "postgresql",
) -> tuple[list[ModuleType], _RecordingOp]:
    """按 base -> head 顺序加载整条 Alembic 迁移链并共享同一个记录器。"""

    script = ScriptDirectory.from_config(_alembic_config())
    revisions = list(reversed(list(script.walk_revisions(base="base", head="heads"))))
    recorder = _RecordingOp(dialect_name=dialect_name)
    modules = [_load_revision_module(Path(rev.path), recorder) for rev in revisions]
    return modules, recorder


def _alembic_config() -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.set_main_option(
        "sqlalchemy.url", "postgresql+psycopg://postgres:postgres@localhost:5432/rag_db"
    )
    return cfg


def test_alembic_graph_has_single_root_starting_at_initial_schema() -> None:
    """迁移目录是单根单头链，根版本为 ``0001_initial_schema``。"""

    script = ScriptDirectory.from_config(_alembic_config())
    bases = script.get_bases()
    heads = script.get_heads()

    assert bases == [BASELINE_REVISION]
    assert len(heads) == 1

    baseline = script.get_revision(BASELINE_REVISION)
    assert baseline is not None
    assert baseline.down_revision is None


def test_initial_schema_matches_orm_metadata_tables_columns_and_indexes() -> None:
    """从 ``0001_initial_schema`` 升级到 ``head`` 建出的表、列与索引必须与 ``Base.metadata`` 逐项一致。"""

    modules, recorder = _load_migration_chain("postgresql")
    for module in modules:
        module.upgrade()

    assert recorder.executed == ["CREATE EXTENSION IF NOT EXISTS vector"]

    # 1) 18 张表逐一对齐
    expected_tables = set(Base.metadata.tables.keys())
    assert set(recorder.created_tables.keys()) == expected_tables

    # 2) 每张表的列名与可空性逐一对齐
    for table_name, orm_table in Base.metadata.tables.items():
        actual_cols = {col.name: col.nullable for col in recorder.created_tables[table_name]}
        expected_cols = {col.name: col.nullable for col in orm_table.columns}
        assert actual_cols == expected_cols, f"表 {table_name} 列定义与 ORM 不一致"

    # 3) 全部索引（含 2 条 PostgreSQL 部分索引）逐一对齐
    expected_indexes = {
        (table_name, idx.name): {
            "columns": [col.name for col in idx.columns],
            "unique": bool(idx.unique),
            "where": str(idx.dialect_options["postgresql"].get("where"))
            if idx.dialect_options["postgresql"].get("where") is not None
            else None,
        }
        for table_name, orm_table in Base.metadata.tables.items()
        for idx in orm_table.indexes
        if idx.name is not None
    }
    assert set(recorder.created_indexes.keys()) == set(expected_indexes.keys())

    for key, exp in expected_indexes.items():
        got = recorder.created_indexes[key]
        assert got["columns"] == exp["columns"], f"索引 {key} 列顺序不一致"
        assert got["unique"] == exp["unique"], f"索引 {key} unique 标志不一致"
        got_where = str(got["postgresql_where"]) if got["postgresql_where"] is not None else None
        assert got_where == exp["where"], f"索引 {key} partial WHERE 不一致"

    # 明确守住两条易被遗漏的 PostgreSQL 部分索引
    assert ("documents", "ix_documents_stale_claim") in recorder.created_indexes
    assert ("documents", "ix_documents_heartbeat") in recorder.created_indexes


def test_initial_schema_upgrade_and_downgrade_are_symmetric() -> None:
    """整条迁移链 ``upgrade()`` 到 ``head`` 再逆序 ``downgrade()`` 必须对称删净所有表、列与索引。"""

    modules, recorder = _load_migration_chain("postgresql")
    for module in modules:
        module.upgrade()
    for module in reversed(modules):
        module.downgrade()

    assert set(recorder.dropped_tables) == set(recorder.created_tables.keys())
    assert len(recorder.dropped_tables) == len(recorder.created_tables)
    assert set(recorder.dropped_indexes) == set(recorder.created_indexes.keys())
    assert len(recorder.dropped_indexes) == len(recorder.created_indexes)


def test_initial_schema_skips_pgvector_extension_on_non_postgresql_dialect() -> None:
    """非 PostgreSQL 方言下不执行 ``CREATE EXTENSION IF NOT EXISTS vector``。"""

    module, recorder = _load_baseline_module("sqlite")
    module.upgrade()

    assert recorder.executed == []


def test_initial_schema_renders_valid_offline_postgresql_ddl(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """离线 ``--sql`` 模式可完整渲染升级到 ``head`` 与降级回 ``base`` 的 PostgreSQL DDL。"""

    command.upgrade(_alembic_config(), "head", sql=True)
    up_sql = capsys.readouterr().out

    assert "CREATE EXTENSION IF NOT EXISTS vector" in up_sql
    assert "VECTOR(1536)" in up_sql
    for table_name in Base.metadata.tables:
        assert f"CREATE TABLE {table_name} (" in up_sql
    assert "ALTER TABLE eval_runs ADD COLUMN hatchet_run_id VARCHAR(128)" in up_sql
    assert (
        "CREATE INDEX ix_documents_stale_claim ON documents (index_claimed_at) WHERE status = 3 AND index_claimed_at IS NOT NULL"
        in up_sql
    )
    assert (
        "CREATE INDEX ix_documents_heartbeat ON documents (index_heartbeat_at) WHERE status = 3 AND index_heartbeat_at IS NOT NULL"
        in up_sql
    )

    command.downgrade(_alembic_config(), "head:base", sql=True)
    down_sql = capsys.readouterr().out

    assert "ALTER TABLE eval_runs DROP COLUMN hatchet_run_id" in down_sql
    for table_name in Base.metadata.tables:
        assert f"DROP TABLE {table_name};" in down_sql
