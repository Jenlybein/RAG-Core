"""Ticket #257 离线验收测试：hard-distractor-v1 复杂版式超长 Markdown 与原生多格式语料（Part 2）。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.eval.dataset import derive_heading_spans, load_corpus
from app.providers.parsers.pdf import PdfParser
from app.utils.markdown_splitter import MarkdownStructuredSplitter

REPO_ROOT = Path(__file__).resolve().parents[1]
CORPUS_HARD_DIR = REPO_ROOT / "eval" / "corpus_hard"
GENERATOR_SCRIPT = REPO_ROOT / "scripts" / "make_hard_multiformat_corpus.py"

EXPECTED_LONG_MD_FILES: tuple[str, ...] = (
    "long_deploy_cluster.md",
    "long_network_ha.md",
    "long_storage_backup.md",
    "long_observability_metrics.md",
    "long_alert_runbook.md",
    "long_api_gateway_ref.md",
    "long_iam_rbac_guide.md",
    "long_edge_upgrade_sop.md",
    "long_dr_failover_plan.md",
    "long_perf_tuning_manual.md",
    "long_k8s_operator_ops.md",
    "long_compliance_baseline.md",
)

EXPECTED_PDF_FILES: tuple[str, ...] = (
    "mf_pdf_hardware_warranty.pdf",
    "mf_pdf_datacenter_acceptance.pdf",
    "mf_pdf_enterprise_sla_contract.pdf",
    "mf_pdf_incident_escalation_matrix.pdf",
)

EXPECTED_DOCX_FILES: tuple[str, ...] = (
    "mf_docx_onboarding_checklist.docx",
    "mf_docx_change_window_policy.docx",
    "mf_docx_billing_reconciliation.docx",
    "mf_docx_security_penetration_sop.docx",
)

EXPECTED_HTML_FILES: tuple[str, ...] = (
    "mf_html_sdk_error_catalog.html",
    "mf_html_webhook_retry_spec.html",
    "mf_html_quota_rate_limits.html",
    "mf_html_console_audit_events.html",
)

EXPECTED_MULTIFORMAT_FILES: tuple[str, ...] = (
    *EXPECTED_PDF_FILES,
    *EXPECTED_DOCX_FILES,
    *EXPECTED_HTML_FILES,
)

EXPECTED_PART2_FILES: tuple[str, ...] = (
    *EXPECTED_LONG_MD_FILES,
    *EXPECTED_MULTIFORMAT_FILES,
)

_H3_RE = re.compile(r"^###\s+.+", re.MULTILINE)
_H4_RE = re.compile(r"^####\s+.+", re.MULTILINE)
_FENCE_BLOCK_RE = re.compile(r"```[a-zA-Z0-9_-]*\n(.*?)```", re.DOTALL)
_TABLE_SEP_RE = re.compile(r"^\|\s*---.*\|$", re.MULTILINE)


def _find_wide_tables(text: str) -> list[tuple[int, int]]:
    """返回文档中所有 Markdown 表格的 (列数, 数据行数) 列表。"""
    tables: list[tuple[int, int]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines) - 1:
        line = lines[i].strip()
        nxt = lines[i + 1].strip()
        if line.startswith("|") and line.endswith("|") and _TABLE_SEP_RE.match(nxt):
            cols = len([c for c in line.strip("|").split("|")])
            data_rows = 0
            j = i + 2
            while j < len(lines) and lines[j].strip().startswith("|"):
                data_rows += 1
                j += 1
            tables.append((cols, data_rows))
            i = j
        else:
            i += 1
    return tables


@pytest.mark.parametrize("filename", EXPECTED_LONG_MD_FILES)
def test_long_markdown_structure_and_splitter_stress(filename: str) -> None:
    """每篇超长混排 Markdown >= 10,000 字，含 h3/h4、宽表、带 # 注释代码块，并触发 section_part > 1 与 table_row。"""
    path = CORPUS_HARD_DIR / filename
    assert path.is_file(), f"缺少超长混排文档: {path}"

    text = path.read_text(encoding="utf-8")
    assert len(text) >= 10_000, f"{filename} 长度不足 10,000 字符（实际 {len(text)}）"
    assert b"\r" not in path.read_bytes(), f"{filename} 必须使用 LF 换行符"

    assert len(_H3_RE.findall(text)) >= 4, f"{filename} 应包含多层 ### 标题"
    assert len(_H4_RE.findall(text)) >= 6, f"{filename} 应包含多层 #### 标题"

    tables = _find_wide_tables(text)
    assert any(cols >= 5 and rows >= 8 for cols, rows in tables), (
        f"{filename} 必须至少包含一张 >=5 列且 >=8 数据行的宽表，实际检测到: {tables}"
    )

    fences = _FENCE_BLOCK_RE.findall(text)
    assert len(fences) >= 2, f"{filename} 应包含多个围栏代码块"
    assert any(any(ln.lstrip().startswith("#") for ln in block.splitlines()) for block in fences), (
        f"{filename} 的围栏代码块内必须包含以 # 开头的注释行以压测围栏感知解析"
    )

    spans = derive_heading_spans(text)
    assert len(spans) >= 10, f"{filename} 应派生丰富的章节区间，实际 {len(spans)}"
    # 确保代码块内注释行不会被误判成标题路径
    for hp in spans:
        assert not hp.endswith(" > "), f"{filename} 存在异常空标题路径: {hp!r}"

    splitter = MarkdownStructuredSplitter(chunk_size=800, chunk_overlap=100, document_id=path.stem)
    pieces = splitter.split(text)
    assert pieces, f"{filename} 切块结果不应为空"

    max_section_part = max(int(p.metadata.get("section_part", 0)) for p in pieces)
    table_chunks = [p for p in pieces if p.metadata.get("chunk_type") == "table"]
    table_row_chunks = [p for p in pieces if p.metadata.get("chunk_type") == "table_row"]
    code_chunks = [p for p in pieces if p.metadata.get("chunk_type") == "code"]

    assert max_section_part > 1, (
        f"{filename} 必须触发多段 section_part 装桶（section_part > 1），实际 max={max_section_part}"
    )
    assert len(table_chunks) >= 1, f"{filename} 应产出整表切片"
    assert len(table_row_chunks) >= 8, f"{filename} 应产出至少 8 条行级表格切片"
    assert len(code_chunks) >= 2, f"{filename} 应产出代码块切片"


_CHINESE_HEADING_RE = re.compile(r"^#{1,3}\s+.*[\u4e00-\u9fff]", re.MULTILINE)


def test_multiformat_generator_and_no_stem_collisions() -> None:
    """生成脚本与 12 份原生多格式资产全部存在，且 24 份 Part 2 语料无同 stem 冲突。"""
    assert GENERATOR_SCRIPT.is_file(), f"缺少多格式语料生成脚本: {GENERATOR_SCRIPT}"

    missing = [
        name for name in EXPECTED_MULTIFORMAT_FILES if not (CORPUS_HARD_DIR / name).is_file()
    ]
    assert not missing, f"缺少原生多格式语料文件: {missing}"

    stems = [Path(name).stem for name in EXPECTED_PART2_FILES]
    assert len(stems) == 24
    assert len(set(stems)) == 24, "Part 2 语料文件存在同 stem 冲突"


@pytest.mark.parametrize("filename", EXPECTED_PDF_FILES)
def test_native_pdf_parses_without_ocr_and_restores_structure(filename: str) -> None:
    """4 份原生 PDF 均走零 OCR 原生文字层抽取，还原多页标记、中文标题与管道表格。"""
    path = CORPUS_HARD_DIR / filename
    assert path.is_file(), f"缺少 PDF 文件: {path}"

    parsed = PdfParser(ocr_mode="off").parse(path.read_bytes(), filename=filename)
    assert parsed.metadata["engine"] == ["native"], (
        f"{filename} 必须走原生抽取，实际 {parsed.metadata}"
    )
    assert parsed.metadata["ocr_pages"] == [], f"{filename} 不应触发 OCR 页"
    assert parsed.metadata["page_count"] >= 2, f"{filename} 应为多页文档"
    assert "<!-- rag:page=1 -->" in parsed.content and "<!-- rag:page=2 -->" in parsed.content
    assert "## 第 1 页" not in parsed.content and "## 第 2 页" not in parsed.content
    assert _CHINESE_HEADING_RE.search(parsed.content), f"{filename} 缺少还原后的中文标题"
    assert "|" in parsed.content and "|---" in parsed.content.replace(" ", ""), (
        f"{filename} 缺少还原后的 Markdown 表格"
    )


def test_load_corpus_parses_all_part2_files_and_derives_rich_heading_spans() -> None:
    """load_corpus 无 OCR 解析 eval/corpus_hard 全部 24 份 Part 2 文件，每份派生丰富章节区间且多格式还原标题与表格。"""
    corpus = load_corpus(CORPUS_HARD_DIR)
    expected_stems = [Path(name).stem for name in EXPECTED_PART2_FILES]
    missing_stems = [stem for stem in expected_stems if stem not in corpus]
    assert not missing_stems, f"load_corpus 未加载到全部 24 份 Part 2 文档: {missing_stems}"

    mf_stems = {Path(name).stem for name in EXPECTED_MULTIFORMAT_FILES}
    for stem in expected_stems:
        content = corpus[stem]
        assert content.strip(), f"{stem} 解析正文不应为空"
        assert "\r" not in content, f"{stem} 不应包含 CR 换行符"

        spans = derive_heading_spans(content)
        assert len(spans) >= 4, (
            f"{stem} 应派生至少 4 个有效章节区间，实际 {len(spans)}: {list(spans)}"
        )

        if stem in mf_stems:
            assert _CHINESE_HEADING_RE.search(content), f"多格式文档 {stem} 应还原中文标题"
            assert "|" in content, f"多格式文档 {stem} 应还原 Markdown 表格标记 '|'"
            splitter = MarkdownStructuredSplitter(
                chunk_size=800, chunk_overlap=100, document_id=stem
            )
            pieces = splitter.split(content)
            table_rows = [p for p in pieces if p.metadata.get("chunk_type") == "table_row"]
            assert len(table_rows) >= 3, f"多格式文档 {stem} 应切出至少 3 条 table_row 行级表片"


def test_multiformat_generator_reproduces_docx_and_html_deterministically(tmp_path: Path) -> None:
    """生成脚本无需额外依赖即可确定性复现与入库文件逐字节一致的 4 份 DOCX 与 4 份 HTML。"""
    import subprocess
    import sys

    proc = subprocess.run(
        [
            sys.executable,
            str(GENERATOR_SCRIPT),
            "--only",
            "docx,html",
            "--output-dir",
            str(tmp_path),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"生成脚本运行失败:\n{proc.stdout}\n{proc.stderr}"

    for filename in EXPECTED_DOCX_FILES:
        generated = tmp_path / filename
        committed = CORPUS_HARD_DIR / filename
        assert generated.is_file(), f"未生成 {filename}"
        assert generated.read_bytes() == committed.read_bytes(), (
            f"{filename} 与脚本重新生成的字节不一致，请重新运行 scripts/make_hard_multiformat_corpus.py"
        )

    for filename in EXPECTED_HTML_FILES:
        generated = tmp_path / filename
        committed = CORPUS_HARD_DIR / filename
        assert generated.is_file(), f"未生成 {filename}"
        assert generated.read_text(encoding="utf-8") == committed.read_text(encoding="utf-8"), (
            f"{filename} 与脚本重新生成的文本不一致，请重新运行 scripts/make_hard_multiformat_corpus.py"
        )


def test_frozen_assets_guard_stays_green() -> None:
    """golden-v1 冻结资产守卫必须保持 100% 通过。"""
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "eval_refs.py"), "check-frozen"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"check-frozen 失败:\n{proc.stdout}\n{proc.stderr}"
