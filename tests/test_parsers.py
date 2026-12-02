"""T1 解析层：5 个 Parser、注册表选择与唯一解析入口。

全部离线：mammoth 与 pdf-inspector 一律 monkeypatch，不读真实 docx / pdf、
不加载 PDFium / ONNX Runtime、不下载 OCR 模型、不联网。HTML 走真实解析
（bs4 + markdownify 都是纯 CPU 库，不需要替身）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import mammoth
import pdf_inspector
import pytest

from app.core.config import settings
from app.core.exceptions import AppError, ErrorCode
from app.models.document import Document
from app.providers.parsers import get_parser_registry
from app.providers.parsers.docx import DocxParser
from app.providers.parsers.html import HtmlParser
from app.providers.parsers.pdf import PdfParser
from app.providers.parsers.text import TextParser
from app.services.document_ingestion import parse_source_file, prepare_document_content


class _StubMessage:
    """mammoth 的 messages 是 ``Message(type, message)`` 命名元组。"""

    def __init__(self, type_: str, message: str) -> None:
        self.type = type_
        self.message = message


class _StubMarkupResult:
    def __init__(self, value: str, messages: list[Any] | None = None) -> None:
        self.value = value
        self.messages = messages or []


def test_text_parser_decodes_utf8() -> None:
    parsed = TextParser().parse("纯文本内容".encode(), filename="notes.txt")

    assert parsed.content == "纯文本内容"
    assert parsed.source_type == "text"
    assert parsed.metadata == {"parser": "text"}


def test_docx_parser_emits_atx_headings(monkeypatch: pytest.MonkeyPatch) -> None:
    # ATX 回归：markdownify 默认是 Setext（``标题\n======``），结构化切块器只认
    # ``#`` / ``##``，所以这里必须看到 ATX 而非下划线。
    result = _StubMarkupResult(
        "<h1>退款政策</h1><h2>申请条件</h2>",
        [_StubMessage("warning", "unrecognised style")],
    )
    monkeypatch.setattr(mammoth, "convert_to_html", lambda _stream: result)

    parsed = DocxParser().parse(b"fake-docx", filename="refund.docx")

    assert "# 退款政策" in parsed.content
    assert "## 申请条件" in parsed.content
    assert "=====" not in parsed.content, "Setext 标题会让结构化切块器漏掉整篇章节"
    assert parsed.source_type == "docx"
    assert parsed.metadata["parser"] == "docx"
    assert parsed.metadata["warnings"] == ["warning: unrecognised style"]


HTML_PAGE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>退款政策 - 帮助中心</title>
  <style>body { color: #333 }</style>
  <script>window.dataLayer = ["ad-slot"];</script>
</head>
<body>
  <nav>首页 / 帮助</nav>
  <h1>退款政策</h1>
  <p>签收后 7 天内可申请退款。</p>
  <h3>申请条件</h3>
  <table>
    <thead><tr><th>项目</th><th>金额</th></tr></thead>
    <tbody><tr><td>运费</td><td>10</td></tr><tr><td>商品</td><td>100</td></tr></tbody>
  </table>
</body>
</html>
"""


def test_html_parser_emits_atx_headings_and_pipe_tables() -> None:
    """HTML 进、markdown 出：``#`` / ``###`` 与 ``|`` 管道表格，与 docx 那条路同形态。"""

    parsed = HtmlParser().parse(HTML_PAGE.encode(), filename="refund.html")

    assert "# 退款政策" in parsed.content
    assert "### 申请条件" in parsed.content
    assert "| 项目 | 金额 |" in parsed.content
    assert "| --- | --- |" in parsed.content
    assert "| 运费 | 10 |" in parsed.content
    assert "| 商品 | 100 |" in parsed.content
    assert "=====" not in parsed.content, "Setext 标题会让结构化切块器漏掉整篇章节"
    # head 是文档外壳：页面标题与脚本都不能混进正文切片。
    assert "退款政策 - 帮助中心" not in parsed.content
    assert "ad-slot" not in parsed.content
    assert parsed.source_type == "html"
    assert parsed.metadata == {"parser": "html"}


def test_html_parser_does_not_steal_markdown_or_text() -> None:
    registry = get_parser_registry()

    assert registry.parse("# 退款政策".encode(), filename="guide.md").source_type == "markdown"
    assert registry.parse("纯文本".encode(), filename="notes.txt").source_type == "text"
    assert registry.parse(HTML_PAGE.encode(), filename="page.html").source_type == "html"
    assert registry.parse(HTML_PAGE.encode(), filename="page.HTM").source_type == "html"


def test_html_parser_rejects_page_with_no_extractable_text() -> None:
    # head 里只剩标题、正文全空白：与 docx 一致，报「内容为空」而不是返回空串。
    page = b"<html><head><title>only a title</title></head><body> \n </body></html>"

    with pytest.raises(AppError) as exc_info:
        HtmlParser().parse(page, filename="blank.html")

    assert exc_info.value.code is ErrorCode.DOCUMENT_CONTENT_EMPTY


def test_html_parser_fails_decode_like_the_other_text_parsers() -> None:
    # 不把解码错误吞成 DOCUMENT_PARSE_FAILED：text / markdown 都是让
    # UnicodeDecodeError 冒泡，HTML 保持同一口径（编码问题要能被单独定位）。
    bad_bytes = b"<h1>\xff\xfe</h1>"

    with pytest.raises(UnicodeDecodeError):
        TextParser().parse(bad_bytes, filename="notes.txt")
    with pytest.raises(UnicodeDecodeError):
        HtmlParser().parse(bad_bytes, filename="page.html")


@dataclass
class _StubProvenance:
    page_number: int
    source: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class _StubPage:
    page_number: int
    markdown: str
    provenance: _StubProvenance


@dataclass
class _StubOcrResult:
    markdown: str
    pages: list[_StubPage]
    page_count: int
    pages_routed_to_ocr: list[int]
    pages_recommending_hosted: list[int]


def _fake_ocr_result(*_args: Any, **_kwargs: Any) -> _StubOcrResult:
    return _StubOcrResult(
        markdown="整篇拼装（本解析器不用它）",
        pages=[
            _StubPage(1, "# 第一章\n\n原生文本", _StubProvenance(1, "native")),
            _StubPage(2, "   ", _StubProvenance(2, "native", ["low confidence"])),
            _StubPage(3, "扫描页 OCR 文本", _StubProvenance(3, "ocr")),
        ],
        page_count=3,
        pages_routed_to_ocr=[3],
        pages_recommending_hosted=[2],
    )


def test_pdf_parser_joins_pages_with_page_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", _fake_ocr_result)

    parsed = PdfParser().parse(b"pdf-bytes", filename="manual.pdf")

    assert "<!-- rag:page=1 -->\n\n# 第一章" in parsed.content
    assert "<!-- rag:page=3 -->\n\n扫描页 OCR 文本" in parsed.content
    assert "<!-- rag:page=2 -->" not in parsed.content, "空白页不应产出页标记"
    assert "## 第 1 页" not in parsed.content, "PDF 解析不再注入伪二级标题"
    assert "## 第 3 页" not in parsed.content, "PDF 解析不再注入伪二级标题"
    assert parsed.source_type == "pdf"
    assert parsed.metadata["parser"] == "pdf"
    assert parsed.metadata["page_count"] == 3
    assert parsed.metadata["engine"] == ["native", "ocr"]
    assert parsed.metadata["ocr_pages"] == [3]
    assert parsed.metadata["pages_recommending_hosted"] == [2]
    assert parsed.metadata["warnings"] == ["low confidence"]


def test_pdf_parser_demotes_page_that_is_only_headings(monkeypatch: pytest.MonkeyPatch) -> None:
    """整页被 OCR 识别成标题时降级成正文，否则整篇文档会切成零个切片。

    实测：扫描页的 OCR 结果常是「## SCANNED PAGE」这种整页标题；若不降级，
    整页全是标题行，结构化切块器按低信息块丢弃，文档索引失败。
    """

    def _heading_only(*_args: Any, **_kwargs: Any) -> _StubOcrResult:
        return _StubOcrResult(
            markdown="## SCANNED PAGE",
            pages=[_StubPage(1, "## SCANNED PAGE", _StubProvenance(1, "ocr"))],
            page_count=1,
            pages_routed_to_ocr=[1],
            pages_recommending_hosted=[],
        )

    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", _heading_only)

    parsed = PdfParser().parse(b"pdf-bytes", filename="scan.pdf")

    assert "<!-- rag:page=1 -->\n\nSCANNED PAGE" in parsed.content
    assert "## 第 1 页" not in parsed.content
    assert "## SCANNED PAGE" not in parsed.content

    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    pieces = MarkdownStructuredSplitter(800, 100, 10).split(parsed.content)
    assert pieces, "扫描页只有标题时也必须产出切片，不能让整篇索引失败"
    assert pieces[0].metadata["page"] == 1
    assert pieces[0].metadata["page_start"] == 1
    assert pieces[0].metadata["page_end"] == 1
    assert "<!-- rag:page=" not in pieces[0].text


def test_pdf_parser_rejects_result_with_no_extractable_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = _StubOcrResult(
        markdown="",
        pages=[
            _StubPage(1, " \n ", _StubProvenance(1, "native")),
            _StubPage(2, "", _StubProvenance(2, "ocr")),
        ],
        page_count=2,
        pages_routed_to_ocr=[2],
        pages_recommending_hosted=[1, 2],
    )
    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", lambda *_a, **_k: empty)

    with pytest.raises(AppError) as exc_info:
        PdfParser().parse(b"pdf-bytes", filename="scan.pdf")

    assert exc_info.value.code is ErrorCode.DOCUMENT_CONTENT_EMPTY


def test_pdf_parser_lets_deployment_errors_propagate(monkeypatch: pytest.MonkeyPatch) -> None:
    # 缺 DLL / 模型获取失败 / OCR 执行错误在 Python 绑定里全是 ValueError：
    # 那是部署或执行问题，不能降级成 DOCUMENT_PARSE_FAILED 的 AppError。
    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise ValueError("failed to load PDFium")

    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", _boom)

    with pytest.raises(ValueError, match="failed to load PDFium"):
        PdfParser().parse(b"pdf-bytes", filename="manual.pdf")


def test_pdf_parser_publishes_native_runtime_paths_as_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 库只读环境变量，不认识 Settings 对象，所以解析前必须把配置写进 os.environ。
    monkeypatch.setenv("PDFIUM_LIB_PATH", "")
    monkeypatch.setenv("ORT_DYLIB_PATH", "")
    monkeypatch.setattr(settings, "PDFIUM_LIB_PATH", "C:/runtime/pdfium.dll")
    monkeypatch.setattr(settings, "ORT_DYLIB_PATH", "C:/runtime/onnxruntime.dll")
    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", _fake_ocr_result)

    PdfParser().parse(b"pdf-bytes", filename="manual.pdf")

    assert os.environ["PDFIUM_LIB_PATH"] == "C:/runtime/pdfium.dll"
    assert os.environ["ORT_DYLIB_PATH"] == "C:/runtime/onnxruntime.dll"


def test_registry_selects_parser_by_filename(monkeypatch: pytest.MonkeyPatch) -> None:
    docx_result = _StubMarkupResult("<h1>退款政策</h1>")
    monkeypatch.setattr(mammoth, "convert_to_html", lambda _stream: docx_result)
    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", _fake_ocr_result)
    registry = get_parser_registry()

    assert registry.parse(b"# hello", filename="a.md").source_type == "markdown"
    assert registry.parse(b"plain", filename="b.txt").source_type == "text"
    assert registry.parse(b"docx-bytes", filename="c.docx").source_type == "docx"
    assert registry.parse(b"pdf-bytes", filename="d.pdf").source_type == "pdf"

    with pytest.raises(AppError) as exc_info:
        registry.parse(b"???", filename="e.xyz")
    assert exc_info.value.code is ErrorCode.DOCUMENT_PARSE_FAILED


def _document(**overrides: Any) -> Document:
    values: dict[str, Any] = {
        "id": "doc-1",
        "tenant_id": "tenant_demo",
        "kb_id": "kb-1",
        "title": "示例文档",
    }
    values.update(overrides)
    return Document(**values)


def test_prepare_uses_stored_content_and_never_reads_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _document(
        content="库内正文",
        source_type="text",
        source_file_path="C:/data/legacy.md",
        source_filename="legacy.md",
    )

    def _must_not_read(_path: Path) -> bytes:
        raise AssertionError("reparse=False 时不该读源文件")

    monkeypatch.setattr(Path, "read_bytes", _must_not_read)

    parsed = prepare_document_content(document)

    assert parsed.content == "库内正文"
    assert parsed.source_type == "text"
    assert parsed.metadata == {"from": "db"}


def test_prepare_with_reparse_reads_the_file_again(monkeypatch: pytest.MonkeyPatch) -> None:
    document = _document(
        content="旧正文",
        source_type="markdown",
        source_file_path="C:/data/doc.md",
        source_filename="doc.md",
    )
    monkeypatch.setattr(Path, "read_bytes", lambda _path: "# 新正文".encode())

    parsed = prepare_document_content(document, reparse=True)

    assert parsed.content == "# 新正文"
    assert parsed.source_type == "markdown"
    assert parsed.metadata["parser"] == "markdown"


def test_prepare_parses_source_file_when_content_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _document(
        content="",
        source_file_path="C:/data/notes.txt",
        source_filename="notes.txt",
    )
    monkeypatch.setattr(Path, "read_bytes", lambda _path: "文件正文".encode())

    parsed = prepare_document_content(document)

    assert parsed.content == "文件正文"
    assert parsed.source_type == "text"


def test_prepare_reports_missing_source_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def _missing(_path: Path) -> bytes:
        raise FileNotFoundError("gone")

    monkeypatch.setattr(Path, "read_bytes", _missing)
    document = _document(source_file_path="C:/data/gone.pdf", source_filename="gone.pdf")

    with pytest.raises(AppError) as exc_info:
        prepare_document_content(document)

    assert exc_info.value.code is ErrorCode.DOCUMENT_PARSE_FAILED
    assert exc_info.value.msg == "source file is missing"


def test_prepare_rejects_parsed_file_with_no_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "read_bytes", lambda _path: b"   \n")
    document = _document(source_file_path="C:/data/blank.txt", source_filename="blank.txt")

    with pytest.raises(AppError) as exc_info:
        prepare_document_content(document)

    assert exc_info.value.code is ErrorCode.DOCUMENT_CONTENT_EMPTY


def test_prepare_rejects_document_with_neither_content_nor_file() -> None:
    document = _document(content="", source_file_path=None)

    with pytest.raises(AppError) as exc_info:
        prepare_document_content(document)

    assert exc_info.value.code is ErrorCode.DOCUMENT_PARSE_FAILED
    assert exc_info.value.msg == "document content and file are both empty"


# ── 重解析侧的入口（#182）：读的是**这一稿自己的**文件 ──


def test_parse_source_file_reads_the_given_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """按传进来的路径读字节：调用方（重解析）拿得到「这一稿的源文件」，而不是文档行那份。"""

    seen: list[str] = []

    def _read(path: Path) -> bytes:
        seen.append(path.name)
        return "# 第三稿".encode()

    monkeypatch.setattr(Path, "read_bytes", _read)

    parsed = parse_source_file("C:/data/doc.v3.md")

    assert seen == ["doc.v3.md"]
    assert parsed.content == "# 第三稿"
    assert parsed.source_type == "markdown"


def test_parse_source_file_rejects_a_draft_without_a_path() -> None:
    """没有源文件的稿次（JSON 提交）重解析 → 20023，不拿库里的正文凑合。"""

    with pytest.raises(AppError) as exc_info:
        parse_source_file(None)

    assert exc_info.value.code is ErrorCode.DOCUMENT_PARSE_FAILED
    assert exc_info.value.msg == "document version has no source file"


# ── 统一 Markdown 规范化契约（#234）：所有非 .md 解析器输出干净的规范化 Markdown ──


def test_text_parser_normalizes_line_endings_control_chars_and_blank_lines() -> None:
    """纯文本解析器应剥离控制字符与 BOM、统一换行、折叠多余空行，同时保留正文结构。"""

    raw = (
        "\ufeff第一段\x00正文\x0b。\r\n\r\n\r\n\r\n"
        "- 条目一\x07  \r\n"
        "- 条目二\t\r\n\r\n\r\n"
        "```python\r\n"
        "x = 1\r\n\r\n\r\n"
        "y = 2\r\n"
        "```\r\n\r\n"
    )
    parsed = TextParser().parse(raw.encode("utf-8"), filename="notes.txt")

    assert "\r" not in parsed.content
    assert "\x00" not in parsed.content
    assert "\x0b" not in parsed.content
    assert "\x07" not in parsed.content
    assert "\ufeff" not in parsed.content
    assert parsed.content.startswith("第一段正文。\n\n- 条目一\n- 条目二\n\n```python\n")
    assert "\n\n\n" not in parsed.content.split("```python")[0]
    assert "x = 1\n\n\ny = 2" in parsed.content, "代码围栏内部空行应原样保留"


def test_html_parser_normalizes_markdown_and_preserves_structures() -> None:
    """HTML 解析器应输出规范化 Markdown：保留标题、列表、表格、代码块，清掉正文内脚本与控制字符。"""

    html = (
        "<html><body>"
        "<script>alert('xss')</script>"
        "<style>.a{color:red}</style>"
        "<h1>接口说明\x00</h1>"
        "<p>第一段\x0c说明。</p>"
        "<p></p><p></p><p></p>"
        "<ul><li>条目甲</li><li>条目乙</li></ul>"
        "<pre><code class='language-python'>print(1)\n</code></pre>"
        "<table><thead><tr><th>列A</th><th>列B</th></tr></thead>"
        "<tbody><tr><td>1</td><td>2</td></tr></tbody></table>"
        "</body></html>"
    )
    parsed = HtmlParser().parse(html.encode("utf-8"), filename="doc.html")

    assert "alert('xss')" not in parsed.content
    assert ".a{color:red}" not in parsed.content
    assert "\x00" not in parsed.content
    assert "\x0c" not in parsed.content
    assert "\n\n\n" not in parsed.content
    assert "# 接口说明" in parsed.content
    assert "条目甲" in parsed.content
    assert "条目乙" in parsed.content
    assert "```" in parsed.content
    assert "print(1)" in parsed.content
    assert "| 列A | 列B |" in parsed.content


def test_docx_parser_normalizes_markdown_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """DOCX 解析器应对 markdownify 产物做统一规范化（清控制字符、折叠多余空行、保留表格与列表）。"""

    html = (
        "<h1>章标题\x00</h1>"
        "<p>段落一\x0b</p>"
        "<br><br><br><br>"
        "<ul><li>项目一</li><li>项目二</li></ul>"
        "<table><tr><th>键</th><th>值</th></tr><tr><td>A</td><td>1</td></tr></table>"
    )
    monkeypatch.setattr(mammoth, "convert_to_html", lambda _stream: _StubMarkupResult(html))

    parsed = DocxParser().parse(b"fake-docx", filename="spec.docx")

    assert "\x00" not in parsed.content
    assert "\x0b" not in parsed.content
    assert "\n\n\n" not in parsed.content
    assert "# 章标题" in parsed.content
    assert "项目一" in parsed.content
    assert "| 键 | 值 |" in parsed.content


def test_pdf_parser_normalizes_markdown_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """PDF 解析器应清除控制字符与多余空行，并将仅含控制字符的页视为空白页跳过。"""

    def _noisy_pdf(*_args: Any, **_kwargs: Any) -> _StubOcrResult:
        return _StubOcrResult(
            markdown="",
            pages=[
                _StubPage(
                    1,
                    "# 第一章\x00\r\n\r\n\r\n\r\n正文段落\x0c  \r\n\r\n| 列1 | 列2 |\r\n| --- | --- |\r\n| a | b |\r\n",
                    _StubProvenance(1, "native"),
                ),
                _StubPage(2, "\x00\x0c  \r\n", _StubProvenance(2, "native")),
            ],
            page_count=2,
            pages_routed_to_ocr=[],
            pages_recommending_hosted=[],
        )

    monkeypatch.setattr(pdf_inspector, "process_pdf_with_ocr_bytes", _noisy_pdf)

    parsed = PdfParser().parse(b"pdf-bytes", filename="noisy.pdf")

    assert "\x00" not in parsed.content
    assert "\x0c" not in parsed.content
    assert "\r" not in parsed.content
    assert "\n\n\n" not in parsed.content
    assert "<!-- rag:page=1 -->" in parsed.content
    assert "<!-- rag:page=2 -->" not in parsed.content
    assert "## 第 1 页" not in parsed.content
    assert "| 列1 | 列2 |" in parsed.content


def test_normalize_markdown_enforces_commonmark_0_to_3_space_closing_fence() -> None:
    """CommonMark 闭围栏只允许 0–3 个前导空格：代码块内 4+ 空格缩进的 ``` 不能提前闭合围栏。"""
    from app.providers.parsers.normalize import normalize_markdown

    raw = (
        "# 示例\n\n\n\n"
        "```markdown\n"
        "    ```\n\n\n"
        "    kept_after_indented_fence = 1\n"
        "   ```\n\n\n\n"
        "围栏外正文。\n"
    )

    normalized = normalize_markdown(raw)

    # 围栏外连续空行折叠为单空行
    assert "# 示例\n\n```markdown\n" in normalized
    assert "   ```\n\n围栏外正文。" in normalized
    # 代码块内 4 空格缩进的 ``` 不能闭合围栏，因此其后的连续空行仍原样保留
    assert "    ```\n\n\n    kept_after_indented_fence = 1" in normalized


# ── Ticket #289: 表格归一化、HTML 外壳去噪与中文编码兜底 ──


def test_text_html_markdown_parsers_decode_gbk_and_gb18030_via_registry() -> None:
    """TXT / HTML / Markdown 在 UTF-8 失败时回退到 GB18030 / GBK 解码，不报乱码或解码异常。"""
    registry = get_parser_registry()

    txt_gbk = "签收后 7 天内可申请退款，请保留完整包装。".encode("gbk")
    html_gb18030 = (
        "<html><body><h1>退款政策</h1><p>中文扩展字：镕、𠮷、€，签收后7天可退。</p></body></html>"
    ).encode("gb18030")
    md_gbk = "# 费用说明\n\n标准版年费 1000 元，含基础技术支持。".encode("gbk")

    parsed_txt = registry.parse(txt_gbk, filename="policy.txt")
    parsed_html = registry.parse(html_gb18030, filename="policy.html")
    parsed_md = registry.parse(md_gbk, filename="pricing.md")

    assert parsed_txt.content == "签收后 7 天内可申请退款，请保留完整包装。"
    assert "# 退款政策" in parsed_html.content
    assert "镕、𠮷、€" in parsed_html.content
    assert "# 费用说明" in parsed_md.content
    assert "标准版年费 1000 元" in parsed_md.content


def test_markdown_and_text_parsers_reject_undecodable_binary_garbage() -> None:
    """真正无法解码的二进制损坏字节仍明确抛出 UnicodeDecodeError，不静默替换乱码。"""
    registry = get_parser_registry()
    binary_garbage = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\xff\xfe\xfd\xfc"

    with pytest.raises(UnicodeDecodeError):
        registry.parse(binary_garbage, filename="corrupt.txt")
    with pytest.raises(UnicodeDecodeError):
        registry.parse(binary_garbage, filename="corrupt.html")
    with pytest.raises(UnicodeDecodeError):
        registry.parse(binary_garbage, filename="corrupt.md")


def test_html_parser_strips_boilerplate_chrome_and_navigation_roles() -> None:
    """HTML 解析应剔除 nav/header/footer/aside/form/noscript 及 role=navigation 外壳，仅保留正文进入切片。"""
    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    html = """<!DOCTYPE html>
    <html>
    <body>
      <header>顶部站点横幅 联系客服</header>
      <nav>首页 / 产品 / 文档</nav>
      <div role="navigation">面包屑导航：帮助中心 &gt; 退款</div>
      <aside>热门文章推荐侧边栏</aside>
      <main>
        <h1>退款政策</h1>
        <p>签收后 7 天内可申请无理由退款。</p>
      </main>
      <form><label>订阅邮箱</label><input type="email" /><button>提交</button></form>
      <noscript>请启用浏览器 JavaScript 以查看完整页面</noscript>
      <footer>版权所有 2026 示例公司 备案号 ICP-123456</footer>
    </body>
    </html>
    """

    parsed = get_parser_registry().parse(html.encode("utf-8"), filename="help.html")
    pieces = MarkdownStructuredSplitter(800, 100, 10).split(parsed.content)
    joined = "\n".join(piece.text for piece in pieces)

    assert "签收后 7 天内可申请无理由退款" in joined
    for noise in (
        "顶部站点横幅",
        "首页 / 产品 / 文档",
        "面包屑导航",
        "热门文章推荐侧边栏",
        "订阅邮箱",
        "请启用浏览器 JavaScript",
        "版权所有 2026",
    ):
        assert noise not in parsed.content
        assert noise not in joined


def test_html_parser_rejects_page_with_only_boilerplate() -> None:
    """只剩外壳噪声、正文为空的 HTML 页面应按 DOCUMENT_CONTENT_EMPTY 拒绝。"""
    html = (
        b"<html><body><nav>Menu</nav><header>Logo</header><footer>Copyright</footer></body></html>"
    )

    with pytest.raises(AppError) as exc_info:
        HtmlParser().parse(html, filename="chrome-only.html")

    assert exc_info.value.code is ErrorCode.DOCUMENT_CONTENT_EMPTY


def test_html_parser_expands_merged_cells_and_multiline_cells_end_to_end() -> None:
    """HTML 含 colspan/rowspan 与单元格换行的表格应展开为列对齐的 GFM 表，并供下游行级展开正确消费。"""
    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    html = """<!DOCTYPE html>
    <html><body>
      <h1>区域报价</h1>
      <table>
        <thead>
          <tr><th>大区</th><th colspan="2">套餐与价格</th></tr>
        </thead>
        <tbody>
          <tr>
            <td rowspan="2">华东</td>
            <td>标准版<br>含税</td>
            <td><p>100元</p><p>每年</p></td>
          </tr>
          <tr>
            <td><b>专业</b>版\n不限量</td>
            <td>200元</td>
          </tr>
        </tbody>
      </table>
    </body></html>
    """

    parsed = get_parser_registry().parse(html.encode("utf-8"), filename="pricing.html")

    assert "| 大区 | 套餐与价格 | 套餐与价格 |" in parsed.content
    assert "| --- | --- | --- |" in parsed.content
    assert "| 华东 | 标准版 含税 | 100元 每年 |" in parsed.content
    assert "| 华东 | 专业版 不限量 | 200元 |" in parsed.content

    pieces = MarkdownStructuredSplitter(800, 100, 10).split(parsed.content)
    table_rows = [p.text for p in pieces if p.metadata.get("chunk_type") == "table_row"]
    assert "大区=华东，套餐与价格=标准版 含税，套餐与价格=100元 每年" in table_rows
    assert "大区=华东，套餐与价格=专业版 不限量，套餐与价格=200元" in table_rows


def test_docx_parser_expands_merged_cells_and_td_only_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DOCX 中 mammoth 产出的无 th 表头、colspan/rowspan 与 <p> 换行表格应正确展开并进入 table_row。"""
    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    # mammoth 对未勾「标题行」的 Word 表格默认输出全 <td> 且单元格内常包多层 <p>。
    html = (
        "<h1>接口配额</h1>"
        "<table>"
        "<tr><td><p>等级</p></td><td><p>QPS</p></td><td><p>备注</p></td></tr>"
        "<tr><td rowspan='2'><p>企业版</p></td><td><p>100</p></td><td><p>基础<br/>线路</p></td></tr>"
        "<tr><td><p>500</p></td><td><p>专线</p><p>加速</p></td></tr>"
        "<tr><td colspan='2'><p>定制版</p></td><td><p>按需评估</p></td></tr>"
        "</table>"
    )
    monkeypatch.setattr(mammoth, "convert_to_html", lambda _stream: _StubMarkupResult(html))

    parsed = get_parser_registry().parse(b"fake-docx", filename="quota.docx")

    assert "| 等级 | QPS | 备注 |" in parsed.content
    assert "| 企业版 | 100 | 基础 线路 |" in parsed.content
    assert "| 企业版 | 500 | 专线 加速 |" in parsed.content
    assert "| 定制版 | 定制版 | 按需评估 |" in parsed.content

    pieces = MarkdownStructuredSplitter(800, 100, 10).split(parsed.content)
    table_rows = [p.text for p in pieces if p.metadata.get("chunk_type") == "table_row"]
    assert "等级=企业版，QPS=100，备注=基础 线路" in table_rows
    assert "等级=企业版，QPS=500，备注=专线 加速" in table_rows
    assert "等级=定制版，QPS=定制版，备注=按需评估" in table_rows


def test_markdown_parser_normalizes_inline_html_tables_and_preserves_fenced_code() -> None:
    """Markdown 正文内联 HTML <table> 转为 GFM 管道表供切块消费；围栏代码块内 <table> 原样保留。"""
    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    raw_md = (
        "# 接口参数\n\n"
        "说明如下：\n\n"
        '<table class="params">\n'
        '  <tr><th>字段</th><th colspan="2">约束</th></tr>\n'
        '  <tr><td rowspan="2">timeout</td><td>必填<br>正整数</td><td>单位秒</td></tr>\n'
        "  <tr><td>默认 30</td><td>上限 120</td></tr>\n"
        "</table>\n\n"
        "示例代码：\n\n"
        "```html\n"
        "<table>\n"
        "  <tr><th>keep_in_code</th></tr>\n"
        "  <tr><td>raw_value</td></tr>\n"
        "</table>\n"
        "```\n\n"
        "~~~html\n"
        "<table><tr><td>tilde_fence_kept</td></tr></table>\n"
        "~~~\n"
    )

    parsed = get_parser_registry().parse(raw_md.encode("utf-8"), filename="api.md")

    assert "| 字段 | 约束 | 约束 |" in parsed.content
    assert "| --- | --- | --- |" in parsed.content
    assert "| timeout | 必填 正整数 | 单位秒 |" in parsed.content
    assert "| timeout | 默认 30 | 上限 120 |" in parsed.content
    assert '<table class="params">' not in parsed.content
    # 围栏代码块内部的 HTML 表格必须一字不改
    assert (
        "<table>\n  <tr><th>keep_in_code</th></tr>\n  <tr><td>raw_value</td></tr>\n</table>"
        in parsed.content
    )
    assert "<table><tr><td>tilde_fence_kept</td></tr></table>" in parsed.content

    pieces = MarkdownStructuredSplitter(800, 100, 10).split(parsed.content)
    table_rows = [p.text for p in pieces if p.metadata.get("chunk_type") == "table_row"]
    assert "字段=timeout，约束=必填 正整数，约束=单位秒" in table_rows
    assert "字段=timeout，约束=默认 30，约束=上限 120" in table_rows


# ── PDF 跨页规整（#291）：去重复页眉页脚、跨页续表合并与断句拼接 ──


def test_normalize_markdown_strips_repeating_headers_footers_and_page_numbers() -> None:
    """≥3 页 PDF 首尾高频重复的短页眉/页脚与纯页码行应被清洗，正常正文不被误删。"""
    from app.providers.parsers.normalize import normalize_markdown

    raw = (
        "<!-- rag:page=1 -->\n\n"
        "星云科技内部机密文档\n\n"
        "# 产品部署指南\n\n"
        "第一页正文介绍系统架构与核心组件。\n\n"
        "第 1 页\n\n"
        "<!-- rag:page=2 -->\n\n"
        "星云科技内部机密文档\n\n"
        "第二页正文说明网络拓扑与端口规划。\n\n"
        "2 / 4\n\n"
        "<!-- rag:page=3 -->\n\n"
        "星云科技内部机密文档\n\n"
        "第三页正文说明高可用部署要求。\n\n"
        "- 3 -\n\n"
        "<!-- rag:page=4 -->\n\n"
        "星云科技内部机密文档\n\n"
        "第四页正文总结运维检查清单。\n\n"
        "Page 4 of 4\n"
    )

    normalized = normalize_markdown(raw)

    assert "星云科技内部机密文档" not in normalized
    assert "第 1 页" not in normalized
    assert "2 / 4" not in normalized
    assert "- 3 -" not in normalized
    assert "Page 4 of 4" not in normalized
    assert "# 产品部署指南" in normalized
    assert "第一页正文介绍系统架构与核心组件。" in normalized
    assert "第二页正文说明网络拓扑与端口规划。" in normalized
    assert "第三页正文说明高可用部署要求。" in normalized
    assert "第四页正文总结运维检查清单。" in normalized


def test_normalize_markdown_keeps_headers_on_two_page_pdf_and_preserves_body() -> None:
    """少于 3 页时不触发页眉页脚清洗，避免误删两页文档中的正常重复短行。"""
    from app.providers.parsers.normalize import normalize_markdown

    raw = (
        "<!-- rag:page=1 -->\n\n"
        "注意事项\n\n"
        "第一页正文内容。\n\n"
        "<!-- rag:page=2 -->\n\n"
        "注意事项\n\n"
        "第二页正文内容。\n"
    )

    normalized = normalize_markdown(raw)

    assert normalized.count("注意事项") == 2


def test_normalize_markdown_merges_cross_page_table_with_repeated_header_and_tracks_pages() -> None:
    """跨页同列数续表合并并去重次页重复表头，切块后单表保留完整页码跨度与逐行页码。"""
    from app.providers.parsers.normalize import normalize_markdown
    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    raw = (
        "<!-- rag:page=1 -->\n\n"
        "# 设备清单\n\n"
        "| 型号 | 价格 |\n"
        "| --- | --- |\n"
        "| XR-100 | 1000 |\n\n"
        "<!-- rag:page=2 -->\n\n"
        "| 型号 | 价格 |\n"
        "| --- | --- |\n"
        "| XR-200 | 2000 |\n\n"
        "<!-- rag:page=3 -->\n\n"
        "| XR-300 | 3000 |\n\n"
        "第三页表后说明。\n"
    )

    normalized = normalize_markdown(raw)

    assert normalized.count("| 型号 | 价格 |") == 1
    assert normalized.count("| --- | --- |") == 1
    assert "| XR-100 | 1000 |" in normalized
    assert "| XR-200 | 2000 |" in normalized
    assert "| XR-300 | 3000 |" in normalized

    pieces = MarkdownStructuredSplitter(document_id="doc-cross-table").split(normalized)
    tables = [p for p in pieces if p.metadata["chunk_type"] == "table"]
    rows = [p for p in pieces if p.metadata["chunk_type"] == "table_row"]
    prose = [p for p in pieces if p.metadata["chunk_type"] == "prose"]

    assert len(tables) == 1
    assert "<!-- rag:page=" not in tables[0].text
    assert "| XR-100 | 1000 |\n| XR-200 | 2000 |\n| XR-300 | 3000 |" in tables[0].text
    assert tables[0].metadata["page"] == 1
    assert tables[0].metadata["page_start"] == 1
    assert tables[0].metadata["page_end"] == 3

    assert [r.text for r in rows] == [
        "型号=XR-100，价格=1000",
        "型号=XR-200，价格=2000",
        "型号=XR-300，价格=3000",
    ]
    assert [r.metadata["page"] for r in rows] == [1, 2, 3]

    assert len(prose) == 1
    assert "第三页表后说明" in prose[0].text
    assert prose[0].metadata["page_start"] == 3
    assert prose[0].metadata["page_end"] == 3


def test_normalize_markdown_does_not_merge_distinct_tables_across_pages() -> None:
    """跨页两张表头不同或列数不同的独立表格不应被错误合并。"""
    from app.providers.parsers.normalize import normalize_markdown
    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    raw = (
        "<!-- rag:page=1 -->\n\n"
        "# 统计\n\n"
        "| 型号 | 价格 |\n"
        "| --- | --- |\n"
        "| A | 100 |\n\n"
        "<!-- rag:page=2 -->\n\n"
        "| 地区 | 销量 |\n"
        "| --- | --- |\n"
        "| 华东 | 50 |\n\n"
        "<!-- rag:page=3 -->\n\n"
        "| 姓名 | 部门 | 角色 |\n"
        "| --- | --- | --- |\n"
        "| 张三 | 研发 | 负责人 |\n"
    )

    normalized = normalize_markdown(raw)
    pieces = MarkdownStructuredSplitter(document_id="doc-distinct-tables").split(normalized)
    tables = [p for p in pieces if p.metadata["chunk_type"] == "table"]

    assert len(tables) == 3
    assert [t.metadata["page"] for t in tables] == [1, 2, 3]


def test_normalize_markdown_joins_unfinished_cross_page_sentences() -> None:
    """页末无句末标点且次页首行为普通正文续行时柔和拼接（中英文均自然衔接），且不破坏页码追踪。"""
    from app.providers.parsers.normalize import normalize_markdown
    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    raw = (
        "<!-- rag:page=1 -->\n\n"
        "# 架构说明\n\n"
        "系统在收到查询请求后会先进行多路召回并结合\n\n"
        "<!-- rag:page=2 -->\n\n"
        "重排模型输出最终结果。\n\n"
        "The pipeline processes every incoming document\n\n"
        "<!-- rag:page=3 -->\n\n"
        "through deterministic markdown normalization.\n\n"
        "第三页独立结尾段。\n"
    )

    normalized = normalize_markdown(raw)

    assert "系统在收到查询请求后会先进行多路召回并结合重排模型输出最终结果。" in normalized
    assert (
        "The pipeline processes every incoming document through deterministic markdown normalization."
        in normalized
    )

    pieces = MarkdownStructuredSplitter(document_id="doc-cross-sentence").split(normalized)
    assert len(pieces) == 1
    assert "系统在收到查询请求后会先进行多路召回并结合重排模型输出最终结果。" in pieces[0].text
    assert (
        "The pipeline processes every incoming document through deterministic markdown normalization."
        in pieces[0].text
    )
    assert pieces[0].metadata["page_start"] == 1
    assert pieces[0].metadata["page_end"] == 3
    assert "<!-- rag:page=" not in pieces[0].text


def test_normalize_markdown_does_not_join_completed_sentence_or_block_starts() -> None:
    """页末已有句末标点，或次页首行为标题、列表、表格、代码块、引用块时不得拼接。"""
    from app.providers.parsers.normalize import normalize_markdown

    raw = (
        "<!-- rag:page=1 -->\n\n"
        "第一页句子已完整结束。\n\n"
        "<!-- rag:page=2 -->\n\n"
        "第二页新段落未加标点\n\n"
        "<!-- rag:page=3 -->\n\n"
        "## 新章节标题\n\n"
        "第三页未完结\n\n"
        "<!-- rag:page=4 -->\n\n"
        "- 列表第一项\n\n"
        "第四页未完结\n\n"
        "<!-- rag:page=5 -->\n\n"
        "> 引用块内容\n\n"
        "第五页未完结\n\n"
        "<!-- rag:page=6 -->\n\n"
        "```python\n"
        "print(1)\n"
        "```\n\n"
        "第六页未完结\n\n"
        "<!-- rag:page=7 -->\n\n"
        "| 列A | 列B |\n"
        "| --- | --- |\n"
        "| 1 | 2 |\n"
    )

    normalized = normalize_markdown(raw)

    assert "第一页句子已完整结束。第二页新段落" not in normalized
    assert "第二页新段落未加标点## 新章节标题" not in normalized
    assert "第三页未完结- 列表第一项" not in normalized
    assert "第四页未完结> 引用块内容" not in normalized
    assert "第五页未完结```python" not in normalized
    assert "第六页未完结| 列A | 列B |" not in normalized


def test_normalize_markdown_preserves_fenced_code_blocks_verbatim_during_cross_page_repair() -> (
    None
):
    """围栏代码块内的页码锚点、页眉页脚样式、管道表与断句行均须原样保留，不得被任何跨页规则改写。"""
    from app.providers.parsers.normalize import normalize_markdown

    fenced_example = (
        "```markdown\n"
        "<!-- rag:page=1 -->\n\n"
        "公司机密页眉\n\n"
        "| 键 | 值 |\n"
        "| --- | --- |\n"
        "| a | 1 |\n\n"
        "第 1 页\n\n"
        "<!-- rag:page=2 -->\n\n"
        "公司机密页眉\n\n"
        "| 键 | 值 |\n"
        "| --- | --- |\n"
        "| b | 2 |\n\n"
        "未完结示例行\n\n"
        "<!-- rag:page=3 -->\n\n"
        "公司机密页眉\n\n"
        "续行示例\n\n"
        "第 3 页\n"
        "```"
    )
    raw = (
        "<!-- rag:page=1 -->\n\n"
        "公司机密页眉\n\n"
        "# 示例规范\n\n"
        f"{fenced_example}\n\n"
        "第 1 页\n\n"
        "<!-- rag:page=2 -->\n\n"
        "公司机密页眉\n\n"
        "第二页正文说明。\n\n"
        "第 2 页\n\n"
        "<!-- rag:page=3 -->\n\n"
        "公司机密页眉\n\n"
        "第三页正文说明。\n\n"
        "第 3 页\n"
    )

    normalized = normalize_markdown(raw)

    # 围栏内部整段逐字节保留
    assert fenced_example in normalized
    # 围栏外的页眉与页码仍被正常清洗
    outside = normalized.replace(fenced_example, "")
    assert "公司机密页眉" not in outside
    assert "第 1 页" not in outside
    assert "第 2 页" not in outside
    assert "第 3 页" not in outside


def test_decode_text_bytes_does_not_turn_corrupted_or_non_gb_bytes_into_gb18030_mojibake() -> None:
    """低置信度损坏字节不得静默解成 GB18030 乱码，高置信度非 GB 字节应按探测编码解码。"""
    from app.providers.parsers.encoding import decode_text_bytes

    # 该字节串在 gb18030 下语法合法（会变成乱码「abc 懒旅 def」），但探测器给出低置信度非 GB 结果，
    # 必须直接拒绝而不是盲回退 gb18030。
    corrupted_gb_valid = b"abc \xc0\xc1\xc2\xc3 def"
    with pytest.raises(UnicodeDecodeError):
        decode_text_bytes(corrupted_gb_valid)

    with pytest.raises(UnicodeDecodeError):
        decode_text_bytes(b"<h1>\xff\xfe</h1>")

    # 合法的非 GB 欧文编码（高连贯性）应按探测编码解码，绝不变成中文 GB18030 乱码。
    latin_bytes = "Überblick über die Änderungen für größere Systeme und Prüfung.".encode("latin-1")
    decoded = decode_text_bytes(latin_bytes)
    assert "Systeme" in decoded
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in decoded)


def test_cross_page_sentence_join_preserves_page_end_and_multiline_continuation() -> None:
    """跨页断句拼接后：切片末句跨页须保留 page_start=1 / page_end=2，且不人为拆断次页多行续段。"""
    from app.providers.parsers.normalize import normalize_markdown
    from app.utils.markdown_splitter import MarkdownStructuredSplitter

    raw = (
        "<!-- rag:page=1 -->\n\n"
        "# 运维手册\n\n"
        "系统在主节点失联后会自动触发选主流程并通知\n\n"
        "<!-- rag:page=2 -->\n\n"
        "所有在线副本切换到新的写入地址。\n"
        "该切换过程在同一段落内继续说明超时阈值与重试退避策略。\n"
    )

    normalized = normalize_markdown(raw)
    pieces = MarkdownStructuredSplitter(document_id="doc-cross-page-end").split(normalized)

    assert len(pieces) == 1
    piece = pieces[0]
    assert "<!-- rag:page=" not in piece.text
    assert (
        "系统在主节点失联后会自动触发选主流程并通知所有在线副本切换到新的写入地址。" in piece.text
    )
    # 次页同一段落的第二行紧跟在拼接句之后，不被人为插入空行拆成两段
    assert (
        "所有在线副本切换到新的写入地址。\n"
        "该切换过程在同一段落内继续说明超时阈值与重试退避策略。" in piece.text
    )
    assert piece.metadata["page_start"] == 1
    assert piece.metadata["page_end"] == 2

    # 当切片恰好在跨页拼接句结尾断开（次页紧接着进入新章节）时，前一片仍须记录 page_start=1 / page_end=2
    split_after_join = (
        "<!-- rag:page=1 -->\n\n"
        "## 第一节\n\n"
        "请求经由网关鉴权后转发到\n\n"
        "<!-- rag:page=2 -->\n\n"
        "下游检索服务。\n\n"
        "## 第二节\n\n"
        "第二节独立内容。\n"
    )
    split_pieces = MarkdownStructuredSplitter(document_id="doc-cross-join-end").split(
        normalize_markdown(split_after_join)
    )
    assert len(split_pieces) == 2
    assert split_pieces[0].text.endswith("请求经由网关鉴权后转发到下游检索服务。")
    assert "<!-- rag:page=" not in split_pieces[0].text
    assert split_pieces[0].metadata["page_start"] == 1
    assert split_pieces[0].metadata["page_end"] == 2
    assert split_pieces[1].metadata["page_start"] == 2
    assert split_pieces[1].metadata["page_end"] == 2
