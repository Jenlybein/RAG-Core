"""解析产物的 Markdown 规范化（#234）。

所有非 `.md` 解析器（PDF / DOCX / HTML / TXT）的产出在交付切块器之前，统一经由
本模块规整：

- 统一换行符（``\\r\\n`` / ``\\r`` → ``\\n``）；
- 清除 BOM（``\\ufeff``）与 C0 / DEL 控制字符（保留 ``\\n`` 与 ``\\t``）；
- 围栏代码块之外：去掉行尾多余空白，将连续 3 个及以上换行折叠为单个空行（``\\n\\n``）；
- 围栏代码块内部：原样保留缩进与空行，避免破坏代码结构；
- 去掉首尾多余空行。
"""

from __future__ import annotations

import re

# C0 控制字符（排除 \t=0x09、\n=0x0a、\r=0x0d）、DEL（0x7f）以及 UTF-8 BOM（\ufeff）。
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]")
_FENCE_OPEN_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
# CommonMark 规范：闭合围栏只允许 0–3 个前导空格；4 个及以上空格缩进的行属于代码块正文，不能提前闭合围栏。
_FENCE_CLOSE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})[ \t]*$")


def normalize_markdown(text: str) -> str:
    """将解析器产出的文本规整为干净的 Markdown。"""

    if not text:
        return ""

    cleaned = _CONTROL_CHARS_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = cleaned.split("\n")

    result: list[str] = []
    fence_marker: str | None = None
    prev_blank = False

    for line in lines:
        if fence_marker is not None:
            result.append(line)
            close_match = _FENCE_CLOSE_RE.match(line)
            if (
                close_match
                and close_match.group(1)[0] == fence_marker[0]
                and len(close_match.group(1)) >= len(fence_marker)
            ):
                fence_marker = None
            prev_blank = False
            continue

        fence_match = _FENCE_OPEN_RE.match(line)
        if fence_match:
            fence_marker = fence_match.group(1)
            result.append(line.rstrip(" \t"))
            prev_blank = False
            continue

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
