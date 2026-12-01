"""LangGraph 作用域边界守卫（ADR-0011 / ADR-0039）。

核心契约：
* ``import langgraph`` / ``from langgraph...`` **仅允许**出现在 ``app/services/research/`` 包内；
* 其余所有 ``app/`` 模块（含 ``/rag/retrieve``、``/rag/rewrite``、``/rag/decompose`` 与检索内核）
  必须保持零 ``langgraph`` 依赖，防止框架编排悄然蔓延到简单线性链路。
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = REPO_ROOT / "app"
ALLOWED_ROOT = APP_ROOT / "services" / "research"


def _langgraph_imports_in(path: Path) -> list[tuple[int, str]]:
    """用 AST 精确提取文件内所有 ``langgraph`` 导入（含函数内惰性导入）。"""

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "langgraph" or alias.name.startswith("langgraph."):
                    hits.append((node.lineno, f"import {alias.name}"))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "langgraph" or module.startswith("langgraph."):
                hits.append((node.lineno, f"from {module} import ..."))
    return hits


def test_langgraph_is_strictly_confined_to_research_package() -> None:
    """除 ``app/services/research/`` 外，``app/`` 下任何文件都不得导入 ``langgraph``。"""

    violations: list[str] = []
    allowed_hits: list[str] = []

    for py_file in sorted(APP_ROOT.rglob("*.py")):
        hits = _langgraph_imports_in(py_file)
        if not hits:
            continue
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        if py_file.is_relative_to(ALLOWED_ROOT):
            allowed_hits.extend(f"{rel}:{line} ({stmt})" for line, stmt in hits)
        else:
            violations.extend(f"{rel}:{line} ({stmt})" for line, stmt in hits)

    assert allowed_hits, "app/services/research/ 内应实际使用 LangGraph 编排"
    assert not violations, (
        "违反 ADR-0011 / ADR-0039 边界：禁止在 app/services/research/ 之外导入 langgraph：\n"
        + "\n".join(violations)
    )


def test_research_package_imports_langgraph_lazily() -> None:
    """``app/services/research/`` 顶层不应直接导入 ``langgraph``，避免拖慢 ``import app.main``。"""

    top_level_hits: list[str] = []
    for py_file in sorted(ALLOWED_ROOT.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "langgraph" or alias.name.startswith("langgraph."):
                        top_level_hits.append(f"{py_file.name}:{node.lineno}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "langgraph" or module.startswith("langgraph."):
                    top_level_hits.append(f"{py_file.name}:{node.lineno}")

    assert not top_level_hits, (
        f"请保持 langgraph 惰性导入（放在 build_research_graph() 内部），发现顶层导入：{top_level_hits}"
    )
