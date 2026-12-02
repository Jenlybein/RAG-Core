"""纯文本解析器：统一编码解码并做 Markdown 规范化。"""

from app.providers.parsers.base import DocumentParser, ParsedDocument
from app.providers.parsers.encoding import decode_text_bytes
from app.providers.parsers.normalize import normalize_markdown


class TextParser(DocumentParser):
    def supports(self, filename: str, mime: str = "") -> bool:
        return filename.lower().endswith(".txt") or mime == "text/plain"

    def parse(self, file_bytes: bytes, *, filename: str) -> ParsedDocument:
        return ParsedDocument(
            content=normalize_markdown(decode_text_bytes(file_bytes)),
            source_type="text",
            metadata={"parser": "text"},
        )
