"""Markdown 解析器：统一编码解码并做 Markdown 规范化（含内联 HTML 表格归一化）。"""

from app.providers.parsers.base import DocumentParser, ParsedDocument
from app.providers.parsers.encoding import decode_text_bytes
from app.providers.parsers.normalize import normalize_markdown


class MarkdownParser(DocumentParser):
    def supports(self, filename: str, mime: str = "") -> bool:
        return filename.lower().endswith((".md", ".markdown")) or mime in (
            "text/markdown",
            "text/x-markdown",
        )

    def parse(self, file_bytes: bytes, *, filename: str) -> ParsedDocument:
        return ParsedDocument(
            content=normalize_markdown(decode_text_bytes(file_bytes)),
            source_type="markdown",
            metadata={"parser": "markdown"},
        )
