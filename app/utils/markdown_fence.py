"""CommonMark 代码围栏识别工具（单一真源）。

供 Markdown 规范化、PDF 跨页修复与结构化切块器共用，避免各处重复定义正则与边界规则：
- 开围栏允许 0–3 个前导空格，使用 3 个及以上反引号（`` ` ``）或波浪号（`` ~ ``）；
- 反引号围栏的 info string 不能包含反引号（避免误伤行内代码 ```` ```foo``` ````）；
- 闭围栏仅允许 0–3 个前导空格，且须与开围栏字符相同、长度不小于开围栏、行尾仅含空白。
"""

from __future__ import annotations

import re

_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")


def match_open_fence(line: str) -> tuple[str, str] | None:
    """识别 CommonMark 代码开围栏，返回 ``(围栏串, 语言标记)``；不匹配则返回 ``None``。"""

    match = _FENCE_OPEN_RE.match(line)
    if not match:
        return None
    fence, rest = match.group(1), match.group(2)
    if fence[0] == "`" and "`" in rest:
        return None
    info = rest.strip()
    language = info.split()[0].lower() if info else ""
    return fence, language


def is_closing_fence(line: str, fence: str) -> bool:
    """判断是否为匹配开围栏 ``fence`` 的闭围栏（0–3 空格 + 同字符且长度 ≥ 开围栏）。"""

    match = _FENCE_CLOSE_RE.match(line)
    if not match:
        return False
    marker = match.group(1)
    return marker[0] == fence[0] and len(marker) >= len(fence)
