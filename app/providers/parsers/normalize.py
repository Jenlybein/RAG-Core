"""解析产物的 Markdown 规范化（#234、#289）。

所有解析器（PDF / DOCX / HTML / TXT / Markdown）的产出在交付切块器之前，统一经由
本模块规整：

- 统一换行符（``\\r\\n`` / ``\\r`` → ``\\n``）；
- 清除 BOM（``\\ufeff``）与 C0 / DEL 控制字符（保留 ``\\n`` 与 ``\\t``）；
- 围栏代码块之外：将内联 HTML ``<table>...</table>`` 归一化为标准 GFM 管道表，
  去掉行尾多余空白，将连续 3 个及以上换行折叠为单个空行（``\\n\\n``）；
- 围栏代码块内部：原样保留缩进、空行与内联 HTML 文本，避免破坏代码结构；
- 去掉首尾多余空行。
"""

from __future__ import annotations

import re

from app.providers.parsers.html_table import html_table_to_gfm

# C0 控制字符（排除 \t=0x09、\n=0x0a、\r=0x0d）、DEL（0x7f）以及 UTF-8 BOM（\ufeff）。
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]")
_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
# CommonMark 规范：闭合围栏只允许 0–3 个前导空格；4 个及以上空格缩进的行属于代码块正文，不能提前闭合围栏。
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")
_TABLE_TAG_RE = re.compile(r"<(/?)table\b[^>]*>", re.IGNORECASE)


def _match_open_fence(line: str) -> str | None:
    match = _FENCE_OPEN_RE.match(line)
    if not match:
        return None
    marker, rest = match.group(1), match.group(2)
    # CommonMark：反引号围栏的 info string 不能包含反引号（避免误判行内代码 ```foo```）。
    if marker[0] == "`" and "`" in rest:
        return None
    return marker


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
            close_match = _FENCE_CLOSE_RE.match(line)
            if (
                close_match
                and close_match.group(1)[0] == fence_marker[0]
                and len(close_match.group(1)) >= len(fence_marker)
            ):
                segments.append((True, buf))
                buf = []
                fence_marker = None
            continue

        marker = _match_open_fence(line)
        if marker is not None:
            if buf:
                segments.append((False, buf))
                buf = []
            fence_marker = marker
            buf.append(line.rstrip(" \t"))
            continue

        buf.append(line)

    if buf:
        segments.append((fence_marker is not None, buf))
    return segments


def normalize_markdown(text: str) -> str:
    """将解析器产出的文本规整为干净的 Markdown。"""

    if not text:
        return ""

    cleaned = _CONTROL_CHARS_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    segments = _split_fenced_segments(cleaned.split("\n"))

    result: list[str] = []
    prev_blank = False

    for is_fenced, seg_lines in segments:
        if is_fenced:
            result.extend(seg_lines)
            prev_blank = False
            continue

        transformed = _replace_inline_html_tables("\n".join(seg_lines))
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

    return "\n".join(result)
