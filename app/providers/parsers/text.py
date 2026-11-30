"""纯文本解析器：UTF-8 解码并做 Markdown 规范化。"""

from app.providers.parsers.base import DocumentParser, ParsedDocument
from app.providers.parsers.normalize import normalize_markdown


class TextParser(DocumentParser):
    def supports(self, filename: str, mime: str = "") -> bool:
        return filename.lower().endswith(".txt") or mime == "text/plain"

    def parse(self, file_bytes: bytes, *, filename: str) -> ParsedDocument:
        return ParsedDocument(
            content=normalize_markdown(file_bytes.decode("utf-8")),
            source_type="text",
            metadata={"parser": "text"},
        )
