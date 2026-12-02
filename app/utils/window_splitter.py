"""窗口切分：按分隔符优先级递归回退，长度按 Qwen token 计。

**为什么不再自写断点搜索**：旧实现是「开一个字符窗口，超了就往回找一个 `\\n`」。
它只认换行，中文句子（以 `。` 结尾）不在判断里；代码块另有一套「空行 → 缩进 → 换行」
的手工规则。两套逻辑都在重复「在哪断最不破坏语义」这件事，而框架已经把它做成
分隔符优先级。

**框架不管的部分仍归我们**：标题栈、章节路径、表格整表与行级片、页码。这些是折叠
（ADR-0013）的前提，`RecursiveCharacterTextSplitter` 一概不产出，所以它只接管
「一片之内怎么再切」。

**代码块按语言切**：先解析围栏的语言标记，能映射到 `Language` 枚举就按语法切，
否则（yaml / toml / shell / 无标记）回退通用分隔符。这里不做手工白名单——枚举里
有就用，没有就退，维护成本为零。

**这里没有「硬切」实现。** 评测要做「算法 × 单位」的交叉对照时，基线的硬切由
`scripts/eval_chunking.py` 自带（见 ADR-0015 §三与词表「朴素基线」）——评测专用的
切法不进生产，否则基线就不再独立，两边的演进会互相牵制。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Final


from app.utils.tokenizer import token_count

if TYPE_CHECKING:  # pragma: no cover —— 只给类型检查用，运行时不导入
    from langchain_text_splitters import Language, RecursiveCharacterTextSplitter

# 长度尺子：生产是 Qwen token；对照实验里可能是字符（`len`）。
LengthFunction = Callable[[str], int]

# 一个切片器的完整签名：文本 → 片列表。
# `marker` 是围栏上的语言标记，空串表示「这段不是代码」。
Slicer = Callable[[str, int, int, str], list[str]]

# 正文分隔符。**中文标点必须在列表里**：`RecursiveCharacterTextSplitter` 的官方
# 示例给的是 `". "`（英文句号 + 空格），只覆盖英文；中文没有空格，会一路塌到
# 最后那层按字硬切。所以中英各给一套，顺序即优先级：
#
#   段落 → 换行 → 句末标点（中英）→ 分句标点 → 兜底按字
#
# 最后那层 `""` 只在「整段没有任何标点」时才生效——没有它，一段无标点的长文本
# 会整块超窗口。
TEXT_SEPARATORS: Final[tuple[str, ...]] = (
    "\n\n",
    "\n",
    "。",
    "！",
    "？",
    ". ",
    "! ",
    "? ",
    "；",
    "; ",
    "",
)

# 代码块：只按行切（空行优先，其次任意换行）。
#
# **刻意不给 `" "` 与 `""`**：那两层会把缩进当分隔符吃掉（`            timeout=60,`
# 被切成 `timeout=60,`），代码片丢失缩进就不可读了。代价是「单行超过窗口」时整行
# 留在片里（超窗口）——这比把语法切碎更好，且真实的超长单行极罕见。
CODE_SEPARATORS: Final[tuple[str, ...]] = ("\n\n", "\n")

# 受保护语法区间（仅作用于正文 `marker == ""`，按优先级匹配）：
# 1. LaTeX 块级公式：$$...$$（允许跨行）
# 2. Markdown 链接：[text](url)（支持内嵌图片与 URL 中单层括号）
# 3. Markdown 图片：![alt](url)
# 4. LaTeX 行内公式：$...$（单行、首尾非空白、闭合 $ 后不跟数字以避开 $100-$200 货币区间）
_PAREN_URL = r"(?:[^()\n\\]|\\.|\([^()\n]*\))+"
_IMAGE_PATTERN = rf"(?<!\\)!\[(?:[^\[\]\n\\]|\\.)*\]\({_PAREN_URL}\)"
_LINK_PATTERN = (
    rf"(?<!\\)\[(?:!\[(?:[^\[\]\n\\]|\\.)*\]\({_PAREN_URL}\)|[^\[\]\n\\]|\\.)+\]\({_PAREN_URL}\)"
)
_DISPLAY_MATH_PATTERN = r"(?<!\\)\$\$(?!\$)[\s\S]+?(?<!\\)\$\$"
_INLINE_MATH_PATTERN = r"(?<!\\)(?<!\$)\$(?!\$)(?!\s)(?:[^$\n\\]|\\.)+?(?<!\s)(?<!\\)\$(?!\$)(?!\d)"

_PROTECTED_SPAN_RE: Final[re.Pattern[str]] = re.compile(
    rf"{_DISPLAY_MATH_PATTERN}|{_LINK_PATTERN}|{_IMAGE_PATTERN}|{_INLINE_MATH_PATTERN}"
)

# 普通正文在受保护区间之外的优先断句分隔符（保留在片段末尾，与 keep_separator="end" 一致）。
_PLAIN_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"(?:\n\n|\n|[。！？；]|[.!?;] )")


def _hard_slice_by_length(text: str, *, size: int, length_function: LengthFunction) -> list[str]:
    """按 `length_function` 二分硬切超长原子串，每步至少前进 1 个字符，保证不死循环。"""

    result: list[str] = []
    start = 0
    total = len(text)
    while start < total:
        lo, hi = start + 1, total
        best = start + 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if length_function(text[start:mid]) <= size:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        result.append(text[start:best])
        start = best
    return result


def _split_oversized_unit(
    text: str, *, size: int, length_function: LengthFunction
) -> list[str]:
    """安全退化切分单个超过整窗上限的片段（长无标点文本或超窗受保护元素）。"""

    splitter = _build(
        size=size,
        overlap=0,
        separators=TEXT_SEPARATORS,
        marker="",
        length_function=length_function,
    )
    parts = [part for part in splitter.split_text(text) if part]
    if len(parts) > 1 and all(length_function(part) <= size for part in parts):
        return parts
    degraded: list[str] = []
    for part in parts or [text]:
        if length_function(part) <= size or len(part) <= 1:
            degraded.append(part)
        else:
            degraded.extend(_hard_slice_by_length(part, size=size, length_function=length_function))
    return degraded


def _split_plain_into_units(
    text: str, *, size: int, length_function: LengthFunction
) -> list[str]:
    """将受保护区间外的普通正文按段落/换行/句末标点拆为细粒度片段。"""

    raw_units: list[str] = []
    pos = 0
    for match in _PLAIN_SPLIT_RE.finditer(text):
        end = match.end()
        if end > pos:
            raw_units.append(text[pos:end])
        pos = end
    if pos < len(text):
        raw_units.append(text[pos:])

    units: list[str] = []
    for unit in raw_units:
        if length_function(unit) <= size:
            units.append(unit)
        else:
            units.extend(_split_oversized_unit(unit, size=size, length_function=length_function))
    return units


def _split_with_protected_spans(
    text: str,
    *,
    spans: list[tuple[int, int]],
    size: int,
    overlap: int,
    length_function: LengthFunction,
) -> list[str]:
    """在保护数学公式、图片与链接边界的前提下按窗口切分正文。"""

    units: list[str] = []
    cursor = 0
    for start, end in spans:
        if start > cursor:
            units.extend(
                _split_plain_into_units(
                    text[cursor:start], size=size, length_function=length_function
                )
            )
        span_text = text[start:end]
        if length_function(span_text) <= size:
            units.append(span_text)
        else:
            units.extend(
                _split_oversized_unit(span_text, size=size, length_function=length_function)
            )
        cursor = end
    if cursor < len(text):
        units.extend(
            _split_plain_into_units(text[cursor:], size=size, length_function=length_function)
        )

    chunks: list[str] = []
    current: list[str] = []
    for unit in units:
        if current and length_function("".join(current) + unit) > size:
            emitted = _trim("".join(current))
            if emitted.strip():
                chunks.append(emitted)
            if overlap > 0:
                while current and (
                    length_function("".join(current)) > overlap
                    or length_function("".join(current) + unit) > size
                ):
                    current.pop(0)
            else:
                current.clear()
        current.append(unit)
    if current:
        emitted = _trim("".join(current))
        if emitted.strip():
            chunks.append(emitted)
    return chunks


def language_of(marker: str) -> Language | None:
    """把围栏上的语言标记映射到 `Language`；不认识就返回 `None`。

    `Language` 是字符串枚举，所以直接按值构造即可——**不做手工白名单**，
    枚举里新增语言不需要改这里。
    """

    marker = (marker or "").strip().lower()
    if not marker:
        return None
    # 惰性 import：`langchain_text_splitters` 冷导入约 1.4 s（含一整套语法分隔符表）。
    # 只有**真的遇到代码块**时才需要它。
    from langchain_text_splitters import Language

    try:
        return Language(marker)
    except ValueError:
        return None


def _trim(piece: str) -> str:
    """只剥首尾换行，**不碰缩进与行内空白**。

    `keep_separator` 会把分隔的换行留在片首，剥掉它片才是从行首开始；而代码的缩进
    是语义，绝不能被 strip。行尾的空白同样不该动——它可能是代码对齐的一部分。
    """

    return piece.strip("\n")


def _build(
    *,
    size: int,
    overlap: int,
    separators: tuple[str, ...],
    marker: str,
    length_function: LengthFunction,
) -> RecursiveCharacterTextSplitter:
    """构造切分器。

    `strip_whitespace=False` 是**代码块的必需项**：框架默认会把每片两端的空白削掉，
    而代码的缩进就是语义——`timeout=60,` 与 `            timeout=60,` 不是同一行。
    正文也用同一个值：两端多出的换行由 `_trim` 收掉，空格本身有意义。

    分隔符归属也按有无语言分开：
    - **无语言**用 `keep_separator="end"`，把「。」「\n\n」留在前一片末尾，
      否则下一片会以标点开头（实测英文片以 `. Delta` 起始）。
    - **有语言**保持框架默认：`from_language` 的分隔符里含 `"\\ndef "` 这类
      关键字，归到前一片会把 `def` 切走，下一片只剩 `b():`——语法就断了。
    """

    language = language_of(marker)
    # 惰性 import：`langchain_text_splitters` 冷导入约 1.4 s（含一整套语法分隔符表），
    # 只有**真的切分文本**时才需要它。
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    if language is not None:
        try:
            return RecursiveCharacterTextSplitter.from_language(
                language=language,
                chunk_size=size,
                chunk_overlap=overlap,
                length_function=length_function,
                strip_whitespace=False,
            )
        except (NotImplementedError, ValueError):
            # `Language` 枚举里有、但框架没实现分隔符表的成员。实测 `perl` 抛的是
            # `ValueError: Language Language.PERL is not implemented yet!`（不是
            # NotImplementedError），两种都要接住——它不该让整篇索引崩掉。
            pass
    return RecursiveCharacterTextSplitter(
        chunk_size=size,
        chunk_overlap=overlap,
        length_function=length_function,
        strip_whitespace=False,
        keep_separator="end",
        separators=list(separators),
    )


def make_slicer(length_function: LengthFunction = token_count) -> Slicer:
    """产出一个切片器：窗口按 `length_function` 计，按分隔符回退。

    参数化的唯一目的是对照实验：同一套逻辑分别用字符尺子与 token 尺子跑一遍，
    才能把「换单位」的影响单独拆出来。生产固定用默认的 token 尺子。
    """

    def slicer(text: str, size: int, overlap: int, marker: str) -> list[str]:
        stripped = text.strip("\n")
        if not stripped:
            return []
        if length_function(stripped) <= size:
            return [stripped]
        if not marker:
            spans = [(m.start(), m.end()) for m in _PROTECTED_SPAN_RE.finditer(stripped)]
            if spans:
                return _split_with_protected_spans(
                    stripped,
                    spans=spans,
                    size=size,
                    overlap=overlap,
                    length_function=length_function,
                )
        separators = CODE_SEPARATORS if marker else TEXT_SEPARATORS
        splitter = _build(
            size=size,
            overlap=overlap,
            separators=separators,
            marker=marker,
            length_function=length_function,
        )
        return [_trim(piece) for piece in splitter.split_text(stripped) if piece.strip()]

    return slicer


# 生产默认：Qwen token 计长 + 分隔符回退。
default_slicer: Final[Slicer] = make_slicer()


def text_pieces(text: str, *, size: int, overlap: int) -> list[str]:
    """把一段正文切成不超过 `size` 个 token 的片；空文本返回空列表。"""

    return default_slicer(text, size, overlap, "")


def code_pieces(text: str, *, marker: str, size: int, overlap: int) -> list[str]:
    """把一段代码切成不超过 `size` 个 token 的片；按围栏语言选择分隔符。

    生产路径由 ``markdown_splitter`` 经 ``default_slicer`` 调用，测试也会直接
    import 它来钉「代码块必须按行边界断开」这条性质——两者缺一不可。
    """

    return default_slicer(text, size, overlap, marker)
