"""解析产物的 Markdown 规范化（#234、#289、#291）。

所有解析器（PDF / DOCX / HTML / TXT / Markdown）的产出在交付切块器之前，统一经由
本模块规整：

- 统一换行符（``\\r\\n`` / ``\\r`` → ``\\n``）；
- 清除 BOM（``\\ufeff``）与 C0 / DEL 控制字符（保留 ``\\n`` 与 ``\\t``）；
- 围栏代码块之外：将内联 HTML ``<table>...</table>`` 归一化为标准 GFM 管道表，
  去掉行尾多余空白，将连续 3 个及以上换行折叠为单个空行（``\\n\\n``）；
- 围栏代码块内部：原样保留缩进、空行与原始文本，避免破坏代码结构；
- 当围栏外存在多个 PDF 页码锚点（``<!-- rag:page=N -->``）时，执行轻量跨页修复：
  1. 多页 PDF（≥3 页）首尾高频重复的短页眉/页脚与纯页码行清洗；
  2. 相邻页末尾与次页开头同列数管道表合并（自动去重次页重复表头并保留页码锚点）；
  3. 相邻页页末无句末标点且次页首行为普通正文续行时的跨页断句柔和拼接；
- 去掉首尾多余空行。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re

from app.providers.parsers.html_table import html_table_to_gfm
from app.utils.provenance import page_from_anchor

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

_HEADING_RE = re.compile(r"^ {0,3}#{1,6}\s+")
_LIST_LINE_RE = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s)")
_HR_RE = re.compile(r"^ {0,3}(?:\*{3,}|-{3,}|_{3,})[ \t]*$")
_PAGE_NUMBER_LINE_RE = re.compile(
    r"^(?:"
    r"第\s*\d+\s*页(?:\s*[/／]?\s*共\s*\d+\s*页)?"
    r"|第\s*\d+\s*[/／]\s*\d+\s*页"
    r"|page\s*\d+(?:\s*(?:of|[/／])\s*\d+)?"
    r"|p\.?\s*\d+"
    r"|\d+\s*[/／]\s*\d+"
    r"|[-–—·•]\s*\d+\s*[-–—·•]"
    r")$",
    re.IGNORECASE,
)
_BARE_INT_RE = re.compile(r"^\d{1,4}$")
_DIGITS_RE = re.compile(r"\d+")

_MIN_PAGES_FOR_CHROME_STRIP = 3
_CHROME_MAX_LENGTH = 80
_CHROME_MIN_RATIO = 0.6

_SENTENCE_END_CHARS = frozenset("。！？；：….!?;:")
_CLOSING_WRAPPER_CHARS = "”’」』》】）)\"']"

@dataclass(slots=True)
class _PageSegment:
    anchor: str
    page_number: int
    lines: list[str]


def _match_open_fence(line: str) -> str | None:
    """识别 CommonMark 代码开围栏，返回围栏串（如 ``` / ~~~~），不匹配则返回 None。"""
    match = _FENCE_OPEN_RE.match(line)
    if not match:
        return None
    marker, rest = match.group(1), match.group(2)
    # CommonMark：反引号围栏的 info string 不能包含反引号（避免误伤行内代码 ```foo```）。
    if marker[0] == "`" and "`" in rest:
        return None
    return marker


def _is_closing_fence(line: str, fence_marker: str) -> bool:
    close_match = _FENCE_CLOSE_RE.match(line)
    return bool(
        close_match
        and close_match.group(1)[0] == fence_marker[0]
        and len(close_match.group(1)) >= len(fence_marker)
    )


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


def _fenced_mask(lines: list[str]) -> list[bool]:
    """标记每一行是否属于围栏代码块（含开/闭围栏行本身）。"""
    mask: list[bool] = []
    fence_marker: str | None = None
    for line in lines:
        if fence_marker is not None:
            mask.append(True)
            if _is_closing_fence(line, fence_marker):
                fence_marker = None
            continue
        opened = _match_open_fence(line)
        if opened is not None:
            fence_marker = opened
            mask.append(True)
            continue
        mask.append(False)
    return mask


def _split_by_page_anchors(lines: list[str]) -> tuple[list[str], list[_PageSegment]]:
    """按围栏外的 ``<!-- rag:page=N -->`` 锚点拆分为前缀与页段列表。"""
    prefix: list[str] = []
    segments: list[_PageSegment] = []
    fence_marker: str | None = None

    for line in lines:
        if fence_marker is not None:
            if segments:
                segments[-1].lines.append(line)
            else:
                prefix.append(line)
            if _is_closing_fence(line, fence_marker):
                fence_marker = None
            continue

        opened = _match_open_fence(line)
        if opened is not None:
            fence_marker = opened
            if segments:
                segments[-1].lines.append(line)
            else:
                prefix.append(line)
            continue

        page_num = page_from_anchor(line)
        if page_num is not None:
            segments.append(_PageSegment(anchor=line.strip(), page_number=page_num, lines=[]))
            continue

        if segments:
            segments[-1].lines.append(line)
        else:
            prefix.append(line)

    return prefix, segments


def _first_non_blank_index(lines: list[str], fenced: list[bool]) -> int | None:
    for idx, line in enumerate(lines):
        if line.strip():
            return None if fenced[idx] else idx
    return None


def _last_non_blank_index(lines: list[str], fenced: list[bool]) -> int | None:
    for idx in range(len(lines) - 1, -1, -1):
        if lines[idx].strip():
            return None if fenced[idx] else idx
    return None


def _is_pipe_table_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or "|" not in stripped:
        return False
    if _HEADING_RE.match(line) or _HR_RE.match(line):
        return False
    return stripped.startswith("|") or stripped.endswith("|") or stripped.count("|") >= 2


def _table_cells(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and "-" in stripped and all(ch in "|-: \t" for ch in stripped)


def _is_page_number_line(line: str, page_number: int) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 40:
        return False
    if _PAGE_NUMBER_LINE_RE.match(stripped):
        return True
    if _BARE_INT_RE.match(stripped) and int(stripped) == page_number:
        return True
    return False


def _is_chrome_candidate(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > _CHROME_MAX_LENGTH:
        return False
    if _HEADING_RE.match(line) or _HR_RE.match(line) or stripped.startswith(">"):
        return False
    if _is_pipe_table_line(line):
        return False
    if _LIST_LINE_RE.match(line) and not _PAGE_NUMBER_LINE_RE.match(stripped):
        return False
    return True


def _strip_edge_page_numbers(segments: list[_PageSegment]) -> None:
    for seg in segments:
        for edge in ("first", "last"):
            fenced = _fenced_mask(seg.lines)
            idx = (
                _first_non_blank_index(seg.lines, fenced)
                if edge == "first"
                else _last_non_blank_index(seg.lines, fenced)
            )
            if idx is not None and _is_page_number_line(seg.lines[idx], seg.page_number):
                del seg.lines[idx]


def _strip_repeating_edge(segments: list[_PageSegment], *, edge: str) -> None:
    total = len(segments)
    exact_counts: Counter[str] = Counter()
    template_counts: Counter[str] = Counter()
    candidates: list[tuple[_PageSegment, int, str, str]] = []

    for seg in segments:
        fenced = _fenced_mask(seg.lines)
        idx = (
            _first_non_blank_index(seg.lines, fenced)
            if edge == "first"
            else _last_non_blank_index(seg.lines, fenced)
        )
        if idx is None:
            continue
        raw_line = seg.lines[idx]
        if not _is_chrome_candidate(raw_line):
            continue
        stripped = raw_line.strip()
        template = _DIGITS_RE.sub("#", stripped)
        exact_counts[stripped] += 1
        if len(template.replace("#", "").strip()) >= 4:
            template_counts[template] += 1
        candidates.append((seg, idx, stripped, template))

    for seg, idx, stripped, template in candidates:
        exact_hit = exact_counts[stripped] >= 2 and (exact_counts[stripped] / total) >= _CHROME_MIN_RATIO
        template_hit = (
            template_counts[template] >= 2
            and (template_counts[template] / total) >= _CHROME_MIN_RATIO
        )
        if exact_hit or template_hit:
            del seg.lines[idx]


def _strip_repeating_headers_and_footers(segments: list[_PageSegment]) -> None:
    """多页 PDF（≥3 页）首尾高频重复的短页眉/页脚与纯页码行清洗。"""
    if len(segments) < _MIN_PAGES_FOR_CHROME_STRIP:
        return
    _strip_edge_page_numbers(segments)
    _strip_repeating_edge(segments, edge="first")
    _strip_repeating_edge(segments, edge="last")
    _strip_edge_page_numbers(segments)


def _trailing_table_info(lines: list[str]) -> tuple[list[str], int] | None:
    """若 ``lines`` 末尾（跳过尾随空行）是一个合法管道表，返回 ``(表头单元格列表, 列数)``。"""
    fenced = _fenced_mask(lines)
    idx = len(lines) - 1
    while idx >= 0 and not lines[idx].strip():
        idx -= 1
    if idx < 0 or fenced[idx] or not _is_pipe_table_line(lines[idx]):
        return None

    rows_rev: list[str] = []
    while idx >= 0:
        if fenced[idx]:
            break
        ln = lines[idx]
        if page_from_anchor(ln) is not None:
            idx -= 1
            continue
        if _is_pipe_table_line(ln):
            rows_rev.append(ln)
            idx -= 1
            continue
        break

    if len(rows_rev) < 2:
        return None
    rows = list(reversed(rows_rev))
    header_cells = _table_cells(rows[0])
    col_count = len(header_cells)
    if col_count < 1:
        return None
    if any(len(_table_cells(row)) != col_count for row in rows):
        return None
    return header_cells, col_count


def _leading_table_info(lines: list[str]) -> tuple[int, int, list[str]] | None:
    """若 ``lines`` 开头（跳过前导空行）紧接管道表，返回 ``(start_idx, end_idx, rows)``。"""
    fenced = _fenced_mask(lines)
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start >= len(lines) or fenced[start] or not _is_pipe_table_line(lines[start]):
        return None

    end = start
    rows: list[str] = []
    while end < len(lines) and not fenced[end] and _is_pipe_table_line(lines[end]):
        rows.append(lines[end])
        end += 1
    return start, end, rows


def _try_merge_cross_page_table(rebuilt: list[str], seg: _PageSegment) -> bool:
    """尝试将 ``seg`` 开头的续表合并到 ``rebuilt`` 末尾的管道表；成功返回 True。"""
    prev_info = _trailing_table_info(rebuilt)
    if prev_info is None:
        return False
    next_info = _leading_table_info(seg.lines)
    if next_info is None:
        return False

    prev_header_cells, prev_col_count = prev_info
    _, end_idx, next_rows = next_info
    if any(len(_table_cells(row)) != prev_col_count for row in next_rows):
        return False

    has_separator = len(next_rows) >= 2 and _is_table_separator(next_rows[1])
    if has_separator:
        if _table_cells(next_rows[0]) != prev_header_cells:
            return False
        merged_rows = next_rows[2:]
    elif len(next_rows) == 1 and _table_cells(next_rows[0]) == prev_header_cells:
        merged_rows = []
    else:
        merged_rows = next_rows

    while rebuilt and not rebuilt[-1].strip():
        rebuilt.pop()
    rebuilt.append(seg.anchor)
    rebuilt.extend(merged_rows)

    rest = seg.lines[end_idx:]
    while rest and not rest[0].strip():
        rest = rest[1:]
    if rest:
        rebuilt.append("")
        rebuilt.extend(rest)
    return True


def _is_cjk_char(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
    )


def _ends_with_sentence_punctuation(line: str) -> bool:
    stripped = line.rstrip().rstrip(_CLOSING_WRAPPER_CHARS).rstrip()
    return bool(stripped) and stripped[-1] in _SENTENCE_END_CHARS


def _is_plain_prose_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False
    if _HEADING_RE.match(line) or _LIST_LINE_RE.match(line) or _HR_RE.match(line):
        return False
    if stripped.startswith(">") or stripped.startswith("<!--"):
        return False
    if _match_open_fence(line) is not None or _is_pipe_table_line(line):
        return False
    return page_from_anchor(line) is None


def _join_prose_lines(prev_line: str, next_line: str) -> str:
    left = prev_line.rstrip()
    right = next_line.lstrip()
    if not left:
        return right
    if not right:
        return left
    if _is_cjk_char(left[-1]) or _is_cjk_char(right[0]) or left.endswith("-"):
        return f"{left}{right}"
    return f"{left} {right}"


def _try_join_cross_page_sentence(rebuilt: list[str], seg: _PageSegment) -> bool:
    """若上一页末行无句末标点且本页首行为普通正文续行，则柔和拼接并保留页码锚点。"""
    prev_fenced = _fenced_mask(rebuilt)
    prev_idx = _last_non_blank_index(rebuilt, prev_fenced)
    if prev_idx is None:
        return False
    prev_line = rebuilt[prev_idx]
    if not _is_plain_prose_line(prev_line) or _ends_with_sentence_punctuation(prev_line):
        return False

    next_fenced = _fenced_mask(seg.lines)
    next_idx = _first_non_blank_index(seg.lines, next_fenced)
    if next_idx is None:
        return False
    next_line = seg.lines[next_idx]
    if not _is_plain_prose_line(next_line):
        return False

    rebuilt[prev_idx] = _join_prose_lines(prev_line, next_line)
    del rebuilt[prev_idx + 1 :]

    rest = seg.lines[next_idx + 1 :]
    while rest and not rest[0].strip():
        rest = rest[1:]
    rebuilt.append("")
    rebuilt.append(seg.anchor)
    if rest:
        rebuilt.append("")
        rebuilt.extend(rest)
    return True


def _repair_pdf_cross_page(lines: list[str]) -> list[str]:
    prefix, segments = _split_by_page_anchors(lines)
    if len(segments) < 2:
        return lines

    _strip_repeating_headers_and_footers(segments)

    rebuilt: list[str] = list(prefix)
    prev_page_number: int | None = None
    for seg in segments:
        is_adjacent = prev_page_number is not None and seg.page_number == prev_page_number + 1
        prev_page_number = seg.page_number
        if is_adjacent and rebuilt and _try_merge_cross_page_table(rebuilt, seg):
            continue
        if is_adjacent and rebuilt and _try_join_cross_page_sentence(rebuilt, seg):
            continue
        if rebuilt and rebuilt[-1] != "":
            rebuilt.append("")
        rebuilt.append(seg.anchor)
        rebuilt.append("")
        rebuilt.extend(seg.lines)
    return rebuilt


def normalize_markdown(text: str) -> str:
    """将解析器产出的文本规整为干净的 Markdown。"""

    if not text:
        return ""

    cleaned = _CONTROL_CHARS_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = _collapse_whitespace(cleaned.split("\n"), convert_html_tables=True)
    lines = _repair_pdf_cross_page(lines)
    lines = _collapse_whitespace(lines)
    return "\n".join(lines)
