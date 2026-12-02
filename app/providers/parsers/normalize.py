"""解析产物的 Markdown 规范化（#234、#289、#291）。

所有解析器（PDF / DOCX / HTML / TXT / Markdown）的产出在交付切块器之前，统一经由
本模块规整：

- 统一换行符（``\\r\\n`` / ``\\r`` → ``\\n``）；
- 清除 BOM（``\\ufeff``）与 C0 / DEL 控制字符（保留 ``\\n`` 与 ``\\t``）；
- 围栏代码块之外：将内联 HTML ``<table>...</table>`` 归一化为标准 GFM 管道表，
  去掉行尾多余空白，将连续 3 个及以上换行折叠为单个空行（``\\n\\n``）；
- 围栏代码块内部：原样保留缩进、空行与原始文本，避免破坏代码结构；
- 当围栏外存在多个 PDF 页码锚点（``<!-- rag:page=N -->``）时，委派
  :mod:`app.providers.parsers.pdf_cross_page` 执行轻量跨页修复；
- 去掉首尾多余空行。
"""

from __future__ import annotations

import re

from app.providers.parsers.html_table import html_table_to_gfm
from app.providers.parsers.pdf_cross_page import repair_pdf_cross_page
from app.utils.markdown_fence import is_closing_fence, match_open_fence

# C0 控制字符（排除 \t=0x09、\n=0x0a、\r=0x0d）、DEL（0x7f）以及 UTF-8 BOM（\ufeff）。
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]")
_TABLE_TAG_RE = re.compile(r"<(/?)table\b[^>]*>", re.IGNORECASE)


def _replace_inline_html_tables(text: str) -> str:
    """将非围栏文本中的顶层 ``<table>...</table>`` 块归一化为标准 GFM 管道表。"""
    if "<table" not in text.lower():
        return text

    parts: list[str] = []
    pos = 0
    depth = 0
    table_start = -1

    for match in _TABLE_TAG_RE.finditer(text):
        is_close = bool(match.group(1))
        if not is_close:
            if depth == 0:
                table_start = match.start()
            depth += 1
        elif depth > 0:
            depth -= 1
            if depth == 0 and table_start >= 0:
                parts.append(text[pos:table_start])
                gfm = html_table_to_gfm(text[table_start : match.end()])
                if gfm:
                    parts.append(f"\n\n{gfm}\n\n")
                pos = match.end()
                table_start = -1

    if pos == 0:
        return text
    parts.append(text[pos:])
    return "".join(parts)


def _split_fenced_segments(lines: list[str]) -> list[tuple[bool, list[str]]]:
    """将行序列拆分为交替的 ``(is_fenced, lines)`` 片段，确保围栏内内容完全受保护。"""
    segments: list[tuple[bool, list[str]]] = []
    buf: list[str] = []
    fence_marker: str | None = None

    for line in lines:
        if fence_marker is not None:
            buf.append(line)
            if is_closing_fence(line, fence_marker):
                segments.append((True, buf))
                buf = []
                fence_marker = None
            continue

        opened = match_open_fence(line)
        if opened is not None:
            if buf:
                segments.append((False, buf))
                buf = []
            fence_marker = opened[0]
            buf.append(line.rstrip(" \t"))
            continue

        buf.append(line)

    if buf:
        segments.append((fence_marker is not None, buf))
    return segments


def _collapse_whitespace(lines: list[str], *, convert_html_tables: bool = False) -> list[str]:
    """围栏外可选归一化内联 HTML 表格、去行尾空白并折叠连续空行；围栏内原样保留。"""
    segments = _split_fenced_segments(lines)
    result: list[str] = []
    prev_blank = False

    for is_fenced, seg_lines in segments:
        if is_fenced:
            result.extend(seg_lines)
            prev_blank = False
            continue

        seg_text = "\n".join(seg_lines)
        transformed = _replace_inline_html_tables(seg_text) if convert_html_tables else seg_text
        for line in transformed.split("\n"):
            trimmed = line.rstrip(" \t")
            if trimmed == "":
                if result and not prev_blank:
                    result.append("")
                    prev_blank = True
                continue

            result.append(trimmed)
            prev_blank = False

    while result and result[-1] == "":
        result.pop()
    return result


def normalize_markdown(text: str) -> str:
    """将解析器产出的文本规整为干净的 Markdown。"""

    if not text:
        return ""

    cleaned = _CONTROL_CHARS_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = _collapse_whitespace(cleaned.split("\n"), convert_html_tables=True)
    lines = repair_pdf_cross_page(lines)
    lines = _collapse_whitespace(lines)
    return "\n".join(lines)
