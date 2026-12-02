"""PDF 跨页 Markdown 轻量修复（#291）。

当 Markdown 文本在围栏代码块之外包含多个页码锚点（``<!-- rag:page=N -->``）时，
执行三项高确定性的跨页修复：
1. 多页 PDF（≥3 页）首尾高频重复的短页眉/页脚与纯页码行清洗；
2. 相邻页末尾与次页开头同列数管道表合并（自动去重次页重复表头并保留页码锚点）；
3. 相邻页页末无句末标点且次页首行为普通正文续行时的跨页断句柔和拼接，
   并将次页锚点内嵌于拼接行末尾以保留 ``page_end = N+1`` 且不人为拆断次页多行续段。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re
from typing import Literal

from app.utils.markdown_fence import is_closing_fence, match_open_fence
from app.utils.provenance import (
    format_page_anchor,
    page_from_anchor,
    strip_inline_page_anchors,
)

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

Edge = Literal["first", "last"]


@dataclass(slots=True)
class _PageSegment:
    anchor: str
    page_number: int
    lines: list[str]


def _fenced_mask(lines: list[str]) -> list[bool]:
    """标记每一行是否属于围栏代码块（含开/闭围栏行本身）。"""
    mask: list[bool] = []
    fence_marker: str | None = None
    for line in lines:
        if fence_marker is not None:
            mask.append(True)
            if is_closing_fence(line, fence_marker):
                fence_marker = None
            continue
        opened = match_open_fence(line)
        if opened is not None:
            fence_marker = opened[0]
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
            if is_closing_fence(line, fence_marker):
                fence_marker = None
            continue

        opened = match_open_fence(line)
        if opened is not None:
            fence_marker = opened[0]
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
    edges: tuple[Edge, Edge] = ("first", "last")
    for seg in segments:
        for edge in edges:
            fenced = _fenced_mask(seg.lines)
            idx = (
                _first_non_blank_index(seg.lines, fenced)
                if edge == "first"
                else _last_non_blank_index(seg.lines, fenced)
            )
            if idx is not None and _is_page_number_line(seg.lines[idx], seg.page_number):
                del seg.lines[idx]


def _strip_repeating_edge(segments: list[_PageSegment], *, edge: Edge) -> None:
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
        exact_hit = (
            exact_counts[stripped] >= 2 and (exact_counts[stripped] / total) >= _CHROME_MIN_RATIO
        )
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
    clean_line, _ = strip_inline_page_anchors(line)
    stripped = clean_line.rstrip().rstrip(_CLOSING_WRAPPER_CHARS).rstrip()
    return bool(stripped) and stripped[-1] in _SENTENCE_END_CHARS


def _is_plain_prose_line(line: str) -> bool:
    if page_from_anchor(line) is not None:
        return False
    clean_line, _ = strip_inline_page_anchors(line)
    stripped = clean_line.strip()
    if not stripped:
        return False
    if _HEADING_RE.match(clean_line) or _LIST_LINE_RE.match(clean_line) or _HR_RE.match(clean_line):
        return False
    if stripped.startswith(">") or stripped.startswith("<!--"):
        return False
    return match_open_fence(clean_line) is None and not _is_pipe_table_line(clean_line)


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
    """若上一页末行无句末标点且本页首行为普通正文续行，则柔和拼接并内嵌页码锚点。

    次页锚点以内联注释形式紧贴在拼接行末尾：
    - 切块器会剥离该内联注释，并让包含该拼接句的切片记录 ``page_end = seg.page_number``；
    - 次页首行之后若还有同一段落的后续行，直接紧接在拼接行之后，不人为插入空行拆段。
    """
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

    clean_prev, prev_anchors = strip_inline_page_anchors(prev_line)
    clean_next, next_anchors = strip_inline_page_anchors(next_line)
    joined = _join_prose_lines(clean_prev, clean_next)
    embedded_anchors = "".join(
        format_page_anchor(p) for p in [*prev_anchors, seg.page_number, *next_anchors]
    )
    rebuilt[prev_idx] = f"{joined}{embedded_anchors}"
    del rebuilt[prev_idx + 1 :]

    rest = seg.lines[next_idx + 1 :]
    if rest:
        rebuilt.extend(rest)
    return True


def repair_pdf_cross_page(lines: list[str]) -> list[str]:
    """对含多个 PDF 页码锚点的行序列执行跨页修复；非多页文档原样返回。"""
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
