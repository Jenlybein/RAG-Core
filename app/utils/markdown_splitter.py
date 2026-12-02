"""Markdown 感知的结构化切块器。

与固定窗口（`WindowTextSplitter`）不同，这里先认标题层级、再在节内断句：
`#` / `##` / `###` 是硬章节边界，决定 `heading_path` / `section_id` / `parent_section_id`；
`####`～`######` 留在所属章节正文内，绝不渗入 `heading_path`，仅在超窗时作为优先切分断点——
「请求 / 响应 / 错误码」这类附属小节因此不会被切得七零八落。

标题栈是整条链路里最容易写错的一处：flush 早一行，后面每个切片的
`heading_path` 都指向错误的章节，而且不会报任何错——只有检索结果会悄悄变差。
所以栈只在 h1/h2/h3 处更新与 flush，且 flush 使用**遇到下一个 h1/h2/h3 之前的**栈内容。

`section_id` 是 `stable_hash(文档 id : 标题路径)`（#143，ADR-0025 决策五）：确定性哈希而
不是随机 ID，重建后同一章节必须仍能对上；**并且带文档 id**，否则两份文档的同名章节会撞
成同一个 id。它**不含版本**——版本由引用方的数据范围表达，不进 id。

因为 id 里要放文档 id，切块器构造时必须知道「我在切哪一份文档」（`document_id`）。不传时
身份退化成「只在本篇内可比」：同一篇两次切仍得同一个 id，但两份文档的同名章节会撞。生产
路径（`IndexingService`）永远传，脚本 / 用例按需传——那里的产物只在自己进程里比较。
"""

import re
from dataclasses import dataclass, field

from app.utils.markdown_fence import is_closing_fence, match_open_fence
from app.utils.provenance import (
    page_from_anchor,
    page_from_heading,
    strip_inline_page_anchors,
)
from app.utils.section_identity import parent_section_id_of, section_id_of
from app.utils.text_splitter import SplitPiece, TextSplitter
from app.utils.tokenizer import token_count
from app.utils.window_splitter import Slicer, default_slicer

_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)")
_LIST_LINE_RE = re.compile(r"^\s*(?:[-*+]\s|\d+\.\s)")
_DISPLAY_MATH_DELIM_RE = re.compile(r"(?<!\\)\$\$")
_SEPARATOR_LINE = "---"
_FENCE = "```"
_TABLE_LEAD_IN_MAX_CHARS = 80
_INTERNAL_SENTENCE_BREAK_RE = re.compile(r"[。！？]|[.!?] ")

_LinePageRange = tuple[int, int] | None


def _single_page_range(page: int | None) -> _LinePageRange:
    return (page, page) if page is not None else None


@dataclass(slots=True)
class _Block:
    """节内的一块内容：kind 是 normal / table / code，lines 是原始行，line_pages 与 lines 等长。"""

    kind: str
    lines: list[str]
    line_pages: list[_LinePageRange] = field(default_factory=list)
    # 代码块围栏上的语言标记（```````python`` → ``python``）；其它块为空串。
    # 与切片器的 `marker` 参数是同一个东西，统一叫 language。
    language: str = ""
    # 代码块原始围栏符号（保留精确字符与长度，如 ``` / ```` / ~~~）。
    fence: str = _FENCE


@dataclass(slots=True)
class _Piece:
    """一块内容切出来的一片文本及其分片序号与物理页码区间。

    `table_part` 与 `code_part` 同构：``0`` 表示未分片，``1..n`` 表示第几段。
    两者刻意不复用同一个字段：同一节里表格与代码块可能同时存在，共用一个序号
    会让「按序拼回」失去边界（表格第 2 段与代码第 2 段无从区分）。
    """

    text: str
    chunk_type: str
    table_part: int = 0
    code_part: int = 0
    page_start: int | None = None
    page_end: int | None = None


class MarkdownStructuredSplitter(TextSplitter):
    """按 Markdown 标题结构切块，并产出可溯源的 metadata。

    标题栈驱动 provenance：h1/h2/h3 是硬章节边界，触发 section flush 并更新栈；
    h4–h6 留在所属章节正文内，不更新栈、不渗入 `heading_path`，仅在超窗时作为优先切分断点。
    栈维护错一处不会抛异常，却会让其后每个切片的出处都错——改动这里必须用
    「标题边界」与「同输入 section_id 稳定」两类测试兜住。
    表格与代码块整块保留；超长节在节内二次切，重叠不跨标题边界。
    `section_id` = ``stable_hash(文档 id : heading_path)``（不含版本），重建后父子关系
    仍能稳定对上，跨文档同名章节也分得开。
    """

    # 切片边界到 h3。再深就不切了：h4 往往是「请求 / 响应 / 错误码」这类
    # 同一件事的附属小节，拆开会让每片失去上下文，只剩几个字段名。
    SECTION_LEVEL = 3

    def __init__(
        self,
        chunk_size: int = 512,
        chunk_overlap: int = 50,
        table_max_rows: int = 10,
        slicer: Slicer = default_slicer,
        *,
        document_id: str = "",
        section_part_max_chars: int = 2000,
    ) -> None:
        if chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        if table_max_rows < 1:
            raise ValueError("table_max_rows must be at least 1")
        if section_part_max_chars < 1:
            raise ValueError("section_part_max_chars must be at least 1")
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.table_max_rows = table_max_rows
        #: 一个**节段**最多多少字（第 16 步 #207）：超过就在片边界开新的一段。
        #: 它是「一条结果不会上万字」的根——检索期的硬上限只是第二道保险。
        self.section_part_max_chars = section_part_max_chars
        # 片内窗口的接缝：默认按 Qwen token + 分隔符回退。评测要跑「硬切」或
        # 「字符尺子」时，把自己的切片器传进来——生产代码里不留这些分支。
        self._slicer = slicer
        # 节的身份证用它 + 标题路径算（见 app.utils.section_identity）。缺省空串是
        # 「只在本篇内可比」：同一篇两次切仍稳定，两份文档的同名章节会撞——生产路径
        # 由 IndexingService 永远传真 id，且有用例钉住这条接线。
        self.document_id = document_id

    def split(self, text: str) -> list[SplitPiece]:
        """扫描全文，按 h1/h2/h3 边界产出一组带 provenance 的切片。"""
        if not text:
            return []
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = normalized.split("\n")
        # 优先使用不可见页码注释锚点（<!-- rag:page=N -->）；
        # 仅当全文未出现注释锚点时，保留历史「## 第 N 页」标题兜底逻辑。
        has_anchors = _has_page_anchors(lines)

        sections: list[tuple[str, list[_Block]]] = []
        stack: list[tuple[int, str]] = []
        blocks: list[_Block] = []
        # 当前分节（仅 h1/h2/h3）的标题路径：h4–h6 留在所属章节正文内作为超窗优先断点，
        # 绝不更新栈，也不渗入 heading_path / section_id / parent_section_id。
        section_path = ""
        # 物理页号：由页码注释锚点（或历史「第 N 页」标题）驱动，逐行记录到块中。
        page: int | None = None
        just_skipped_anchor = False

        def flush_section() -> None:
            nonlocal blocks
            sections.append((section_path, blocks))
            blocks = []

        index = 0
        while index < len(lines):
            line = lines[index]
            if has_anchors:
                anchor_page = page_from_anchor(line)
                if anchor_page is not None:
                    # 注释锚点只推进当前页号，不触发 flush_section、不改动标题栈，
                    # 确保跨页同一章节保持连续的 heading_path 与 section_id。
                    page = anchor_page
                    just_skipped_anchor = True
                    index += 1
                    continue
            if just_skipped_anchor:
                just_skipped_anchor = False
                if not line.strip() and (
                    not blocks or blocks[-1].kind != "normal" or not blocks[-1].lines[-1].strip()
                ):
                    index += 1
                    continue
            heading = _HEADING_RE.match(line)
            if heading:
                level = len(heading.group(1))
                title = heading.group(2).strip()
                if not has_anchors:
                    marker = page_from_heading(title)
                    if marker is not None:
                        # 历史文档兜底：先 flush 上一节（它属于上一页），再切换页号——
                        # 顺序反了会把上一页的整节标到新页上。
                        flush_section()
                        page = marker
                        _push_heading(stack, level, title)
                        section_path = _join_stack(stack)
                        blocks.append(
                            _Block(
                                kind="normal", lines=[line], line_pages=[_single_page_range(page)]
                            )
                        )
                        index += 1
                        continue
                if level <= self.SECTION_LEVEL:
                    flush_section()
                    _push_heading(stack, level, title)
                    section_path = _join_stack(stack)
                    blocks.append(
                        _Block(kind="normal", lines=[line], line_pages=[_single_page_range(page)])
                    )
                else:
                    _append_normal_line(blocks, line, _single_page_range(page))
                index += 1
                continue
            if line.strip() == _SEPARATOR_LINE:
                index += 1
                continue
            open_fence = match_open_fence(line)
            if open_fence is not None:
                fence, language = open_fence
                code_lines, index = _collect_code_block(lines, index, fence)
                blocks.append(
                    _Block(
                        kind="code",
                        lines=code_lines,
                        line_pages=[_single_page_range(page)] * len(code_lines),
                        language=language,
                        fence=fence,
                    )
                )
                continue
            if "|" in line:
                table_lines, table_pages, table_end_page, next_index = _collect_table_run(
                    lines, index, page=page, has_anchors=has_anchors
                )
                if len(table_lines) >= 2:
                    blocks.append(
                        _Block(
                            kind="table",
                            lines=table_lines,
                            line_pages=[_single_page_range(pg) for pg in table_pages],
                        )
                    )
                    page = table_end_page
                    index = next_index
                    continue
            if has_anchors:
                clean_line, inline_pages = strip_inline_page_anchors(line)
                if inline_pages:
                    on_line = [p for p in (page, *inline_pages) if p is not None]
                    _append_normal_line(blocks, clean_line, (min(on_line), max(on_line)))
                    page = inline_pages[-1]
                    index += 1
                    continue
            _append_normal_line(blocks, line, _single_page_range(page))
            index += 1

        flush_section()
        return self._assemble(sections)

    def _assemble(self, sections: list[tuple[str, list[_Block]]]) -> list[SplitPiece]:
        pieces: list[SplitPiece] = []
        for heading_path, blocks in sections:
            # 重复过滤只比较本节内紧邻的上一片；每节 flush 时重置基线。
            # 跨节重复的模板内容各有各的出处，不能因为文本相同就被静默删掉。
            last_text: str | None = None
            kept: list[_Piece] = []
            for piece in self._build_section_texts(blocks):
                if not piece.text.strip() or _is_heading_only(piece.text):
                    continue
                if piece.text == last_text:
                    continue
                kept.append(piece)
                last_text = piece.text
            section_part = 0
            part_chars = 0
            for order_index, piece in enumerate(kept):
                # table_row 是整表片的检索投影，折叠时折回所属 table（不拼入节正文）；
                # 它必须继承紧邻整表片的 section_part 与 section_id，不重复计入节段字数预算。
                if piece.chunk_type != "table_row":
                    # 一个 h2/h3 可能上万字，而「一条结果代表一节」意味着检索期会把它整节交出去。
                    # 所以在这里就把超长的节**切成节段**：只在片边界下刀，永不切句；
                    # 段与段是不同的节（`section_id` 含段号），折叠时不会又并回去。
                    if part_chars and part_chars + len(piece.text) > self.section_part_max_chars:
                        section_part += 1
                        part_chars = 0
                    part_chars += len(piece.text) + 2
                pieces.append(
                    SplitPiece(
                        text=piece.text,
                        metadata=_metadata(
                            heading_path,
                            order_index,
                            piece.chunk_type,
                            piece.table_part,
                            piece.code_part,
                            page_start=piece.page_start,
                            page_end=piece.page_end,
                            document_id=self.document_id,
                            section_part=section_part,
                        ),
                    )
                )
        return pieces

    def _build_section_texts(self, blocks: list[_Block]) -> list[_Piece]:
        produced: list[_Piece] = []
        # 同一节内出现过的表格文本，用于把重复表格整体折叠（连同行级片）。
        seen_tables: set[str] = set()
        # 节内顺序递增的表格编号：同一叶子节出现多张不同表格时，必须分配不同 table_part，
        # 否则在 UNIT_TABLE 折叠中会因共享 (doc, unit_id, "1") 而相互覆盖。
        next_table_part = 1
        for block_index, block in enumerate(blocks):
            if block.kind == "code":
                # 未分片时序号为 0，分片后才从 1 开始编号——「0 表示整块」这条
                # 语义让消费方不用先数总数才知道该不该拼回。
                #
                # 切分前剥掉首尾两根围栏行，让 `from_language` 的语法分隔符匹配行首；
                # 切分后再按原始围栏符号与语言标记重新补齐围栏，保证每片代码都是合法的 Markdown 代码块。
                body = _code_body(block.lines, block.fence)
                if not body.strip():
                    continue
                code_page_start, code_page_end = _page_range(block.line_pages)
                fence_shell = f"{block.fence}{block.language}\n\n{block.fence}"
                fence_overhead = self._measure_overhead(fence_shell)
                code_window = max(1, self.chunk_size - fence_overhead)
                code_overlap = min(self.chunk_overlap, max(0, code_window - 1))
                code_pieces = self._slicer(body, code_window, code_overlap, block.language)
                if len(code_pieces) == 1:
                    produced.append(
                        _Piece(
                            text=_wrap_code_fence(code_pieces[0], block.language, block.fence),
                            chunk_type="code",
                            page_start=code_page_start,
                            page_end=code_page_end,
                        )
                    )
                else:
                    for code_part, piece_body in enumerate(code_pieces, start=1):
                        produced.append(
                            _Piece(
                                text=_wrap_code_fence(piece_body, block.language, block.fence),
                                chunk_type="code",
                                code_part=code_part,
                                page_start=code_page_start,
                                page_end=code_page_end,
                            )
                        )
                continue
            if block.kind == "table":
                groups = self._table_groups_with_pages(block.lines, block.line_pages)
                lead_in = (
                    _extract_table_lead_in(blocks[block_index - 1])
                    if len(groups) > 1 and block_index > 0
                    else None
                )
                for group_lines, group_pages in groups:
                    raw_table = "\n".join(group_lines).strip("\n")
                    table_text = f"{lead_in}\n\n{raw_table}" if lead_in else raw_table
                    # 同一节内完全相同的表格整体跳过（连同它的行级片）。行级片插在
                    # 整表片之后，两片之间不再紧邻，_assemble 的相邻去重对表格失效，
                    # 所以去重必须按「表格组」在这里做，保持「同节重复表格折叠为一片」
                    # 的老行为。
                    if table_text in seen_tables:
                        continue
                    seen_tables.add(table_text)
                    header_rows = (
                        2 if len(group_lines) >= 2 and _is_table_separator(group_lines[1]) else 1
                    )
                    data_pages = group_pages[header_rows:]
                    table_page_start, table_page_end = _page_range(data_pages or group_pages)
                    table_part = next_table_part
                    next_table_part += 1
                    produced.append(
                        _Piece(
                            text=table_text,
                            chunk_type="table",
                            table_part=table_part,
                            page_start=table_page_start,
                            page_end=table_page_end,
                        )
                    )
                    for row_text, row_page in _table_row_entries(group_lines, group_pages):
                        produced.append(
                            _Piece(
                                text=row_text,
                                chunk_type="table_row",
                                table_part=table_part,
                                page_start=row_page,
                                page_end=row_page,
                            )
                        )
                continue
            if block.kind == "normal":
                sub_texts = self._split_normal_block("\n".join(block.lines))
                page_ranges = _resolve_normal_piece_pages(block.lines, block.line_pages, sub_texts)
                for text, (p_start, p_end) in zip(sub_texts, page_ranges):
                    produced.append(
                        _Piece(
                            text=text,
                            chunk_type=_classify_text(text),
                            page_start=p_start,
                            page_end=p_end,
                        )
                    )
        return produced

    def _measure_overhead(self, text: str) -> int:
        """计量代码围栏开销：默认切片器走 Qwen token，自定义切片器按字符计量，不强绑全局分词器。"""
        if self._slicer is default_slicer:
            return token_count(text)
        return len(text)

    def _fits_window(self, text: str) -> bool:
        """判断一段正文是否能在单个 ``chunk_size`` 窗口内完整容纳。"""
        stripped = text.strip("\n")
        if not stripped:
            return True
        if self._slicer is default_slicer:
            return token_count(stripped) <= self.chunk_size
        return len(self._slicer(stripped, self.chunk_size, self.chunk_overlap, "")) <= 1

    def _split_normal_block(self, text: str) -> list[str]:
        """切分普通正文块：未超窗整块保留；超窗时优先按 h4→h5→h6 边界递归切分。"""
        stripped = text.strip("\n")
        if not stripped:
            return []
        if self._slicer is default_slicer:
            if token_count(stripped) <= self.chunk_size:
                return [stripped]
        else:
            initial = self._slicer(stripped, self.chunk_size, self.chunk_overlap, "")
            if len(initial) <= 1:
                return initial
        pieces = self._split_by_deep_headings(stripped, level=self.SECTION_LEVEL + 1)
        return _attach_orphan_headings(pieces)

    def _split_by_deep_headings(self, text: str, *, level: int) -> list[str]:
        """在超窗正文内依次以 h4 / h5 / h6 为优先断点递归切分，保标题在子块开头。"""
        for heading_level in range(level, 7):
            segments = _merge_heading_only_segments(_split_at_heading_level(text, heading_level))
            if len(segments) < 2:
                continue
            packed = self._pack_segments(segments)
            result: list[str] = []
            for group in packed:
                if self._fits_window(group):
                    result.append(group)
                else:
                    result.extend(self._split_by_deep_headings(group, level=heading_level + 1))
            return result
        return self._split_preserving_lists(text)

    def _split_preserving_lists(self, text: str) -> list[str]:
        """将列表条目组视为优先原子块，超窗时尽量在列表边界断开而非从列表中间切断。"""
        units = _merge_heading_only_segments(_group_prose_and_lists(text))
        if len(units) < 2:
            return self._slicer(text, self.chunk_size, self.chunk_overlap, "")
        result: list[str] = []
        for group in self._pack_segments(units):
            if self._fits_window(group):
                result.append(group)
            else:
                result.extend(self._slicer(group, self.chunk_size, self.chunk_overlap, ""))
        return result

    def _pack_segments(self, segments: list[str]) -> list[str]:
        """将相邻子段贪心合入同一窗口，不拆碎短子段，也不把下一段标题拖进上一段。"""
        packed: list[str] = []
        current = ""
        for segment in segments:
            if not current:
                current = segment
                continue
            candidate = f"{current}\n\n{segment}"
            if self._fits_window(candidate):
                current = candidate
            else:
                packed.append(current)
                current = segment
        if current:
            packed.append(current)
        return packed

    def _table_groups_with_pages(
        self, rows: list[str], line_pages: list[_LinePageRange]
    ) -> list[tuple[list[str], list[_LinePageRange]]]:
        """把表格与对应行页号同步切成若干组；每组顶部保留表头（header + 分隔行）。"""
        pages: list[_LinePageRange] = (
            line_pages if len(line_pages) == len(rows) else [None] * len(rows)
        )
        header_rows = 2 if len(rows) >= 2 and _is_table_separator(rows[1]) else 1
        header = rows[:header_rows]
        header_pages = pages[:header_rows]
        data_rows = rows[header_rows:]
        data_pages = pages[header_rows:]
        if not data_rows or len(data_rows) <= self.table_max_rows:
            return [(rows, pages)]
        return [
            (
                [*header, *data_rows[start : start + self.table_max_rows]],
                [*header_pages, *data_pages[start : start + self.table_max_rows]],
            )
            for start in range(0, len(data_rows), self.table_max_rows)
        ]


def _extract_table_lead_in(prev_block: _Block) -> str | None:
    """提取紧邻多片表格前的 1 句简短前提说明；无说明或为长/多句段落时返回 ``None``。"""
    if prev_block.kind != "normal":
        return None
    idx = len(prev_block.lines) - 1
    while idx >= 0 and not prev_block.lines[idx].strip():
        idx -= 1
    if idx < 0:
        return None
    para_lines: list[str] = []
    while idx >= 0:
        line = prev_block.lines[idx]
        if not line.strip() or _HEADING_RE.match(line):
            break
        para_lines.append(line)
        idx -= 1
    if len(para_lines) != 1:
        return None
    candidate = para_lines[0].strip()
    if not candidate or len(candidate) > _TABLE_LEAD_IN_MAX_CHARS:
        return None
    if (
        _HEADING_RE.match(candidate)
        or _LIST_LINE_RE.match(candidate)
        or candidate.startswith(">")
        or candidate.startswith("<!--")
        or candidate == _SEPARATOR_LINE
    ):
        return None
    if _INTERNAL_SENTENCE_BREAK_RE.search(candidate[:-1]):
        return None
    return candidate


def _table_cells(line: str) -> list[str]:
    """把 `| a | b |` 拆成 `["a", "b"]`；首尾竖线不算空单元格。"""

    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _table_row_entries(
    group: list[str], group_pages: list[_LinePageRange]
) -> list[tuple[str, int | None]]:
    """把一组表格的每个数据行拼成「列名=值，列名=值」，并附带该行物理页号。

    整表片回答「对比这几个型号」这类问题，行级片回答「XR-2100 的光模块多少钱」
    这类问题。后者若只给一行裸数据，向量还得靠表头才知道每列是什么；拼上列名
    之后，单元格自己就带语义，脱离表头也能读懂。

    表头与分隔行不是数据；空单元格（含行尾多出来的空段）不产出 `列名=`，
    否则会造出「配件=」这种没有信息量的噪声。
    """

    header_rows = 2 if len(group) >= 2 and _is_table_separator(group[1]) else 1
    headers = _table_cells(group[0])
    pages = group_pages if len(group_pages) == len(group) else [None] * len(group)
    entries: list[tuple[str, int | None]] = []
    for row, row_page_range in zip(group[header_rows:], pages[header_rows:]):
        cells = _table_cells(row)
        pairs: list[str] = []
        for position, value in enumerate(cells):
            if not value:
                continue
            name = headers[position] if position < len(headers) else ""
            pairs.append(f"{name}={value}" if name else value)
        if pairs:
            row_page = row_page_range[0] if row_page_range is not None else None
            entries.append(("，".join(pairs), row_page))
    return entries


def _push_heading(stack: list[tuple[int, str]], level: int, title: str) -> None:
    while stack and stack[-1][0] >= level:
        stack.pop()
    stack.append((level, title))


def _join_stack(stack: list[tuple[int, str]]) -> str:
    return " > ".join(title for _, title in stack)


def _code_body(lines: list[str], fence: str = _FENCE) -> str:
    """剥掉首尾围栏，返回纯代码文本。

    保留围栏会让每片都以围栏行开头，`from_language` 的语法分隔符按行首
    匹配，围栏行会把规则打断——于是长代码块可能一片都不切。
    """

    if not lines:
        return ""
    head = lines[1:] if match_open_fence(lines[0]) is not None else lines
    tail = head[:-1] if head and is_closing_fence(head[-1], fence) else head
    return "\n".join(tail)


def _wrap_code_fence(body: str, language: str, fence: str = _FENCE) -> str:
    """为代码切片按原始围栏符号与长度补齐 ``<fence><lang>`` ... ``<fence>`` 围栏。"""
    open_fence = f"{fence}{language}" if language else fence
    return f"{open_fence}\n{body}\n{fence}"


def _collect_code_block(lines: list[str], start: int, fence: str) -> tuple[list[str], int]:
    """从开围栏行收集到匹配的闭围栏行；未闭合时保留到文末。"""
    index = start + 1
    while index < len(lines):
        if is_closing_fence(lines[index], fence):
            index += 1
            break
        index += 1
    return lines[start:index], index


def _is_table_candidate_line(candidate: str) -> bool:
    if not candidate.strip():
        return False
    if _HEADING_RE.match(candidate) or candidate.strip() == _SEPARATOR_LINE:
        return False
    return match_open_fence(candidate) is None and "|" in candidate


def _collect_table_run(
    lines: list[str],
    start: int,
    *,
    page: int | None = None,
    has_anchors: bool = False,
) -> tuple[list[str], list[int | None], int | None, int]:
    """收集连续含 `|` 的行；空行、标题、分隔线、代码围栏会截断表格。

    若 ``has_anchors`` 为真，允许表格行之间穿插 ``<!-- rag:page=N -->`` 页码锚点
    （跨页续表合并产物）：锚点推进当前页号但不进入表格正文行，从而同时保留单张连续表格与精确逐行页码。
    """
    run: list[str] = []
    run_pages: list[int | None] = []
    cur_page = page
    index = start
    while index < len(lines):
        candidate = lines[index]
        if has_anchors:
            anchor_page = page_from_anchor(candidate)
            if anchor_page is not None:
                lookahead = index + 1
                while lookahead < len(lines) and page_from_anchor(lines[lookahead]) is not None:
                    lookahead += 1
                if lookahead < len(lines) and _is_table_candidate_line(lines[lookahead]):
                    cur_page = anchor_page
                    index += 1
                    continue
                break
        if not _is_table_candidate_line(candidate):
            break
        run.append(candidate)
        run_pages.append(cur_page)
        index += 1
    return run, run_pages, cur_page, index


def _is_table_separator(line: str) -> bool:
    """判断第二行是否为 `| --- | --- |` 这类分隔行。"""
    stripped = line.strip()
    return bool(stripped) and "-" in stripped and all(ch in "|-: \t" for ch in stripped)


def _append_normal_line(blocks: list[_Block], line: str, page_range: _LinePageRange) -> None:
    if blocks and blocks[-1].kind == "normal":
        blocks[-1].lines.append(line)
        blocks[-1].line_pages.append(page_range)
    else:
        blocks.append(_Block(kind="normal", lines=[line], line_pages=[page_range]))


def _has_page_anchors(lines: list[str]) -> bool:
    """扫描围栏代码块之外的行，判断文档是否包含 ``<!-- rag:page=N -->`` 页码注释锚点。"""
    index = 0
    while index < len(lines):
        open_fence = match_open_fence(lines[index])
        if open_fence is not None:
            fence, _ = open_fence
            _, index = _collect_code_block(lines, index, fence)
            continue
        if page_from_anchor(lines[index]) is not None or strip_inline_page_anchors(lines[index])[1]:
            return True
        index += 1
    return False


def _page_range(pages: list[_LinePageRange]) -> tuple[int | None, int | None]:
    valid = [rng for rng in pages if rng is not None]
    if not valid:
        return None, None
    return min(rng[0] for rng in valid), max(rng[1] for rng in valid)


def _resolve_normal_piece_pages(
    lines: list[str],
    line_pages: list[_LinePageRange],
    sub_texts: list[str],
) -> list[tuple[int | None, int | None]]:
    """为普通正文块切出的每个子片计算精确的 ``(page_start, page_end)``。"""
    if not sub_texts:
        return []
    valid_ranges = [rng for rng in line_pages if rng is not None]
    if not valid_ranges:
        return [(None, None)] * len(sub_texts)
    min_page = min(rng[0] for rng in valid_ranges)
    max_page = max(rng[1] for rng in valid_ranges)
    if min_page == max_page:
        return [(min_page, max_page)] * len(sub_texts)

    full_text = "\n".join(lines)
    line_spans: list[tuple[int, int, int, int]] = []
    offset = 0
    for ln, rng in zip(lines, line_pages):
        end = offset + len(ln)
        if ln.strip() and rng is not None:
            line_spans.append((offset, end, rng[0], rng[1]))
        offset = end + 1

    fallback = (min_page, max_page)
    results: list[tuple[int | None, int | None]] = []
    cursor = 0
    for piece_text in sub_texts:
        pos = full_text.find(piece_text, cursor)
        if pos == -1:
            pos = full_text.find(piece_text)
        if pos != -1:
            end_pos = pos + len(piece_text)
            pages: list[int] = []
            for s, e, p_start, p_end in line_spans:
                if e > pos and s < end_pos:
                    pages.append(p_start)
                    pages.append(p_end)
            cursor = pos
        else:
            pages = []
            line_cursor = cursor
            first_match: int | None = None
            for ln in piece_text.split("\n"):
                if not ln.strip():
                    continue
                ln_pos = full_text.find(ln, line_cursor)
                if ln_pos == -1:
                    ln_pos = full_text.find(ln)
                if ln_pos != -1:
                    if first_match is None:
                        first_match = ln_pos
                    ln_end = ln_pos + len(ln)
                    for s, e, p_start, p_end in line_spans:
                        if e > ln_pos and s < ln_end:
                            pages.append(p_start)
                            pages.append(p_end)
                    line_cursor = ln_end
            if first_match is not None:
                cursor = first_match
        results.append((min(pages), max(pages)) if pages else fallback)
    return results


def _is_heading_only(text: str) -> bool:
    lines = [line for line in text.split("\n") if line.strip()]
    return bool(lines) and all(_HEADING_RE.match(line) for line in lines)


def _merge_heading_only_segments(segments: list[str]) -> list[str]:
    """将前导纯标题段并入紧随其后的正文段，避免父标题因后续子节超窗而沦为孤立标题片被丢弃。"""
    merged: list[str] = []
    pending: list[str] = []
    for segment in segments:
        if _is_heading_only(segment):
            pending.append(segment)
            continue
        if pending:
            merged.append("\n\n".join([*pending, segment]))
            pending.clear()
        else:
            merged.append(segment)
    if pending:
        merged.append("\n\n".join(pending))
    return merged


def _attach_orphan_headings(pieces: list[str]) -> list[str]:
    """兜底将切分后残余的前导纯标题片前置到紧随其后的有效正文片，防止标题丢失。"""
    return _merge_heading_only_segments(pieces)


def _split_at_heading_level(text: str, level: int) -> list[str]:
    """按指定层级标题（如 h4=`#### `）切分正文，标题行保留在各自子块开头。"""
    segments: list[str] = []
    current: list[str] = []
    for line in text.split("\n"):
        match = _HEADING_RE.match(line)
        if match and len(match.group(1)) == level and current:
            chunk = "\n".join(current).strip("\n")
            if chunk:
                segments.append(chunk)
            current = [line]
        else:
            current.append(line)
    tail = "\n".join(current).strip("\n")
    if tail:
        segments.append(tail)
    return segments


def _group_prose_and_lists(text: str) -> list[str]:
    """把一段文本按「非列表正文 / 连续列表组（含条目间空行与缩进续行）」拆成原子块序列。

    多行 LaTeX 块级公式（``$$...$$``）内部的行（如 ``- x``、``1. y``）不会被误判为
    Markdown 列表项，确保公式整体原样送达 ``window_splitter`` 受保护切分。
    """
    lines = text.split("\n")
    units: list[str] = []
    current: list[str] = []
    in_list = False
    has_list = False
    in_math_block = False

    def flush() -> None:
        chunk = "\n".join(current).strip("\n")
        if chunk:
            units.append(chunk)
        current.clear()

    for idx, line in enumerate(lines):
        math_delim_count = len(_DISPLAY_MATH_DELIM_RE.findall(line))
        if in_math_block:
            current.append(line)
            if math_delim_count % 2 == 1:
                in_math_block = False
            continue
        if math_delim_count % 2 == 1:
            if in_list and line[:1] not in (" ", "\t"):
                flush()
                in_list = False
            in_math_block = True
            current.append(line)
            continue

        stripped = line.strip()
        is_list_item = bool(_LIST_LINE_RE.match(line))
        if in_list:
            if is_list_item or (stripped and line[:1] in (" ", "\t")):
                current.append(line)
                continue
            if not stripped:
                # 空行后面若仍是列表项或缩进续行，则归属同一松散列表组。
                next_non_blank = next((ln for ln in lines[idx + 1 :] if ln.strip()), "")
                if _LIST_LINE_RE.match(next_non_blank) or next_non_blank[:1] in (" ", "\t"):
                    current.append(line)
                    continue
            flush()
            in_list = False
            if stripped:
                current.append(line)
        else:
            if is_list_item:
                flush()
                in_list = True
                has_list = True
                current.append(line)
            else:
                current.append(line)

    flush()
    return units if has_list else [text]


def _classify_text(text: str) -> str:
    """按非空行多数派分类：列表行占比过半才算 list，其余算 prose。"""
    lines = [line for line in text.split("\n") if line.strip()]
    if not lines:
        return "prose"
    list_lines = sum(1 for line in lines if _LIST_LINE_RE.match(line))
    return "list" if list_lines > len(lines) / 2 else "prose"


def _metadata(
    heading_path: str,
    order_index: int,
    chunk_type: str,
    table_part: int,
    code_part: int = 0,
    *,
    page_start: int | None = None,
    page_end: int | None = None,
    document_id: str = "",
    section_part: int = 0,
) -> dict[str, object]:
    """一片的 provenance。节的身份证由 :mod:`app.utils.section_identity` 算（只有那一份）。

    ``section_part`` 是**节段号**（第 16 步 #207）：一个超长的章节（h1～h3）在片边界被切成若干段后，
    段与段是不同的节，所以它进 ``section_id`` 的种子；``0`` 与切段之前逐字节相同。

    `parent_section_id` 仍是「上一级路径算出来的那个 id」——只是现在与 `section_id` 用
    同一份算法、同一个文档 id，于是父节自己有正文时，它一定等于父节那一片的 `section_id`；
    父节只有标题、正文全在子节里的情况下，父节本身**不产切片**（标题行被 `_is_heading_only`
    滤掉），那个 id 在本版本里没有切片与之对应。这是切块器的既有行为，不是身份算法的问题：
    核对脚本因此把悬空父 id 分成「父节无正文」与「身份对不上」两档，只有后者算错。
    """

    return {
        "heading_path": heading_path,
        "section_part": section_part,
        "section_id": section_id_of(
            document_id=document_id, heading_path=heading_path, part=section_part
        ),
        "parent_section_id": parent_section_id_of(
            document_id=document_id, heading_path=heading_path
        ),
        "order_index": order_index,
        "chunk_type": chunk_type,
        "table_part": table_part,
        "code_part": code_part,
        "page": page_start,
        "page_start": page_start,
        "page_end": page_end,
    }
