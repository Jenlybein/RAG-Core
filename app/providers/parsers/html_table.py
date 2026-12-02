"""公共 HTML 表格预处理器（#289）。

供 DOCX 解析器（``mammoth`` 转 HTML 之后）、HTML 解析器（外壳去噪之后）以及
Markdown 规范化阶段的内联 HTML ``<table>`` 归一化三处共同复用：

- 展开 ``colspan`` 与 ``rowspan`` 合并单元格，保证每行列数严格对齐；
- 规整单元格内换行（``<br>`` / ``<p>`` / ``<div>`` / ``<li>`` / ``\\n``）为单行干净文本，
  同时不破坏 ``<b>`` / ``<code>`` 等行内标签的字符拼接；
- 统一将首行提升为 ``<thead><tr><th>...``，避免 ``markdownify`` 对全 ``<td>`` 表格
  产出空表头 ``|  |  |`` 导致下游 ``table_row`` 行级展开丢失列名。
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, NavigableString, Tag

_BLOCK_CELL_TAGS = frozenset(
    {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "tr"}
)
_WHITESPACE_RE = re.compile(r"\s+")
_MAX_SPAN = 100


def _parse_span(raw: object, *, limit: int = _MAX_SPAN) -> int:
    if raw is None:
        return 1
    try:
        value = int(str(raw).strip())
    except ValueError:
        return 1
    if value < 1:
        return 1
    return min(value, limit)


def _collect_cell_fragments(node: Tag | NavigableString, out: list[str]) -> None:
    if isinstance(node, NavigableString):
        out.append(str(node))
        return
    name = (node.name or "").lower()
    if name == "br":
        out.append("\n")
        return
    is_block = name in _BLOCK_CELL_TAGS
    if is_block:
        out.append("\n")
    for child in node.children:
        if isinstance(child, (Tag, NavigableString)):
            _collect_cell_fragments(child, out)
    if is_block:
        out.append("\n")


def _extract_cell_text(cell: Tag) -> str:
    fragments: list[str] = []
    for child in cell.children:
        if isinstance(child, (Tag, NavigableString)):
            _collect_cell_fragments(child, fragments)
    raw = "".join(fragments)
    return _WHITESPACE_RE.sub(" ", raw).strip()


def _direct_table_rows(table: Tag) -> list[Tag]:
    """仅收集归属于当前 ``table`` 的 ``<tr>``，避免吞入嵌套子表的行。"""
    rows: list[Tag] = []
    for tr in table.find_all("tr"):
        if tr.find_parent("table") is table:
            rows.append(tr)
    return rows


def _table_to_grid(table: Tag) -> list[list[str]]:
    rows = _direct_table_rows(table)
    if not rows:
        return []

    total_rows = len(rows)
    occupied: dict[tuple[int, int], str] = {}
    max_col = 0

    for row_idx, tr in enumerate(rows):
        cells = [
            child
            for child in tr.children
            if isinstance(child, Tag) and (child.name or "").lower() in ("th", "td")
        ]
        col = 0
        for cell in cells:
            while (row_idx, col) in occupied:
                col += 1
            colspan = _parse_span(cell.get("colspan"))
            rowspan = _parse_span(cell.get("rowspan"), limit=total_rows - row_idx)
            text = _extract_cell_text(cell)
            for dr in range(rowspan):
                for dc in range(colspan):
                    occupied.setdefault((row_idx + dr, col + dc), text)
            col += colspan
            if col > max_col:
                max_col = col

    if max_col == 0:
        return []

    grid = [
        [occupied.get((r, c), "") for c in range(max_col)]
        for r in range(total_rows)
    ]
    # 过滤掉全空且无实际内容的退化表格。
    if not any(cell for row in grid for cell in row):
        return []
    return grid


def _grid_to_gfm(grid: list[list[str]]) -> str:
    if not grid:
        return ""

    def _format_row(row: list[str]) -> str:
        escaped = [cell.replace("|", "\\|") for cell in row]
        return "| " + " | ".join(escaped) + " |"

    col_count = len(grid[0])
    lines = [
        _format_row(grid[0]),
        "| " + " | ".join("---" for _ in range(col_count)) + " |",
    ]
    for row in grid[1:]:
        lines.append(_format_row(row))
    return "\n".join(lines)


def expand_html_tables(root: BeautifulSoup | Tag) -> None:
    """原地展开 DOM 中所有 ``<table>`` 的合并单元格与单元格换行。"""
    # 从内向外遍历，避免嵌套表格互相干扰。
    soup_factory = root if isinstance(root, BeautifulSoup) else BeautifulSoup("", "html.parser")
    for table in reversed(root.find_all("table")):
        if table.attrs is None:
            continue
        grid = _table_to_grid(table)
        if not grid:
            table.decompose()
            continue

        new_table = soup_factory.new_tag("table")
        thead = soup_factory.new_tag("thead")
        head_tr = soup_factory.new_tag("tr")
        for cell_text in grid[0]:
            th = soup_factory.new_tag("th")
            th.string = cell_text
            head_tr.append(th)
        thead.append(head_tr)
        new_table.append(thead)

        if len(grid) > 1:
            tbody = soup_factory.new_tag("tbody")
            for row in grid[1:]:
                body_tr = soup_factory.new_tag("tr")
                for cell_text in row:
                    td = soup_factory.new_tag("td")
                    td.string = cell_text
                    body_tr.append(td)
                tbody.append(body_tr)
            new_table.append(tbody)

        table.replace_with(new_table)


def preprocess_html_tables(html: str) -> str:
    """对 HTML 字符串中的表格做合并单元格展开与单元格换行规整。"""
    if "<table" not in html.lower():
        return html
    soup = BeautifulSoup(html, "html.parser")
    expand_html_tables(soup)
    return str(soup)


def html_table_to_gfm(table_html: str) -> str:
    """将单个 HTML ``<table>...</table>`` 片段直接转为标准 GFM 管道表。"""
    soup = BeautifulSoup(table_html, "html.parser")
    table = soup.find("table")
    if not isinstance(table, Tag):
        return table_html
    grid = _table_to_grid(table)
    return _grid_to_gfm(grid)
