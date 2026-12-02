"""页号识别：从页码注释锚点（``<!-- rag:page=N -->``）或历史 ``## 第 N 页`` 标题中读取物理页号。

PDF 解析器为每页起点插入不可见的标准 HTML 注释锚点 ``<!-- rag:page=N -->``，
不破坏文档原有标题层级、不切断跨页章节；结构化切块器消费该锚点，在落库正文中
剥离注释并在元数据中记录 ``page`` / ``page_start`` / ``page_end``。

对于未重解析的历史文档，若全文未出现页码注释锚点，则继续沿用 ``page_from_heading``
识别旧版 ``## 第 N 页`` 标题（向后兼容）。
"""

from __future__ import annotations

import re

_PAGE_TITLE_RE = re.compile(r"^第\s*(\d+)\s*页\s*$")
_PAGE_ANCHOR_RE = re.compile(r"^\s*<!--\s*rag:page=(\d+)\s*-->\s*$")
_INLINE_PAGE_ANCHOR_RE = re.compile(r"<!--\s*rag:page=(\d+)\s*-->")


def format_page_anchor(page: int) -> str:
    """生成标准 PDF 页码注释锚点。"""

    return f"<!-- rag:page={page} -->"


def page_from_anchor(line: str) -> int | None:
    """若整行是页码注释锚点（``<!-- rag:page=N -->``）则返回页号，否则返回 None。"""

    match = _PAGE_ANCHOR_RE.match(line or "")
    return int(match.group(1)) if match else None


def strip_inline_page_anchors(line: str) -> tuple[str, list[int]]:
    """剥离行内嵌的 ``<!-- rag:page=N -->`` 锚点，返回 ``(清洗后文本, 按出现顺序的页号列表)``。"""

    if not line or "rag:page=" not in line:
        return line, []
    pages = [int(match.group(1)) for match in _INLINE_PAGE_ANCHOR_RE.finditer(line)]
    if not pages:
        return line, []
    cleaned = _INLINE_PAGE_ANCHOR_RE.sub("", line)
    return cleaned, pages


def page_from_heading(title: str) -> int | None:
    """标题若是纯「第 N 页」则返回页号，否则返回 None。

    只认**整行就是页标记**的标题。正文里出现「见第 3 页」这种引用不应改变
    当前页号，否则引用句会把后续整节都标到错误页上。
    """

    match = _PAGE_TITLE_RE.match((title or "").strip())
    return int(match.group(1)) if match else None
