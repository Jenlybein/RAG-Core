"""Markdown 解析器：统一编码解码并做 Markdown 规范化（含内联 HTML 表格归一化）。"""

import re

from app.providers.parsers.base import DocumentParser, ParsedDocument
from app.providers.parsers.encoding import decode_text_bytes
from app.providers.parsers.normalize import normalize_markdown

_INLINE_HTML_TABLE_HINT_RE = re.compile(r"<table\b", re.IGNORECASE)


class MarkdownParser(DocumentParser):
    def supports(self, filename: str, mime: str = "") -> bool:
        return filename.lower().endswith((".md", ".markdown")) or mime in (
            "text/markdown",
            "text/x-markdown",
        )

    def parse(self, file_bytes: bytes, *, filename: str) -> ParsedDocument:
        decoded = decode_text_bytes(file_bytes)
        content = (
            normalize_markdown(decoded) if _INLINE_HTML_TABLE_HINT_RE.search(decoded) else decoded
        )
        return ParsedDocument(
            content=content,
            source_type="markdown",
            metadata={"parser": "markdown"},
        )
