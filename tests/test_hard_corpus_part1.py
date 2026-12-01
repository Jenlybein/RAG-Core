"""Ticket #256 高干扰语料 Part 1（60 篇同构型号/版本/复盘/纪要/分散政策）离线校验测试。"""

from __future__ import annotations

import re
from pathlib import Path

from app.eval.dataset import compute_corpus_hash, derive_heading_spans, load_corpus
from app.utils.markdown_splitter import MarkdownStructuredSplitter
from scripts.eval_refs import check_frozen

REPO_ROOT = Path(__file__).resolve().parents[1]
CORPUS_HARD_DIR = REPO_ROOT / "eval" / "corpus_hard"

PART1_PREFIXES: tuple[str, ...] = ("hw_", "rel_", "inc_", "min_cab_", "pol_")

EXPECTED_MODEL_MANUALS: tuple[str, ...] = (
    "hw_ng410_manual.md",
    "hw_ng420_manual.md",
    "hw_ng420pro_manual.md",
    "hw_ng510_manual.md",
    "hw_ng520_manual.md",
)

EXPECTED_RELEASE_NOTES: tuple[str, ...] = (
    "rel_v3_1.md",
    "rel_v3_2.md",
    "rel_v3_3.md",
    "rel_v3_4.md",
    "rel_v4_0.md",
    "rel_v4_1.md",
    "rel_v4_2.md",
    "rel_v4_3.md",
)

EXPECTED_INCIDENTS: tuple[str, ...] = tuple(f"inc_2025_{idx:02d}.md" for idx in range(1, 11))

EXPECTED_CAB_MINUTES: tuple[str, ...] = tuple(f"min_cab_{idx:02d}.md" for idx in range(1, 10))

POLICY_DOMAINS: tuple[str, ...] = ("billing", "refund", "sla", "change", "security")

EXPECTED_POLICIES: tuple[str, ...] = (
    *(
        f"pol_{domain}_{suffix}.md"
        for domain in POLICY_DOMAINS
        for suffix in ("current", "deprecated_2023", "amendment_2025", "exceptions", "faq")
    ),
    "pol_billing_deprecated_2024.md",
    "pol_sla_gov_edition.md",
    "pol_security_audit_addendum.md",
)

EXPECTED_PART1_FILES: frozenset[str] = frozenset(
    (
        *EXPECTED_MODEL_MANUALS,
        *EXPECTED_RELEASE_NOTES,
        *EXPECTED_INCIDENTS,
        *EXPECTED_CAB_MINUTES,
        *EXPECTED_POLICIES,
    )
)

EXPECTED_PART1_STEMS: frozenset[str] = frozenset(Path(name).stem for name in EXPECTED_PART1_FILES)

_EMPTY_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s*$")


def test_part1_corpus_has_exact_60_expected_markdown_files() -> None:
    """eval/corpus_hard 下符合 Part 1 前缀的 Markdown 文件必须严格为指定的 60 篇。"""
    assert len(EXPECTED_PART1_FILES) == 60
    assert CORPUS_HARD_DIR.is_dir(), f"语料目录不存在: {CORPUS_HARD_DIR}"

    actual_part1 = {
        path.name
        for path in CORPUS_HARD_DIR.iterdir()
        if path.is_file() and path.suffix.lower() == ".md" and path.name.startswith(PART1_PREFIXES)
    }
    assert actual_part1 == EXPECTED_PART1_FILES


def test_part1_corpus_loads_without_collisions_and_hash_is_deterministic() -> None:
    """load_corpus 无 stem 冲突且 compute_corpus_hash 在重复调用下完全确定。"""
    corpus_first = load_corpus(CORPUS_HARD_DIR)
    corpus_second = load_corpus(CORPUS_HARD_DIR)

    assert EXPECTED_PART1_STEMS.issubset(corpus_first.keys())
    assert compute_corpus_hash(corpus_first) == compute_corpus_hash(corpus_second)
    assert len(compute_corpus_hash(corpus_first)) == 12


def test_part1_docs_have_rich_headings_valid_spans_and_clean_structured_chunks() -> None:
    """全部 60 篇均具备实质正文、完整标题层次、合法 derive_heading_spans 与干净结构化切块。"""
    corpus = load_corpus(CORPUS_HARD_DIR)

    for stem in sorted(EXPECTED_PART1_STEMS):
        text = corpus[stem]
        assert len(text) >= 1000, f"{stem}: 内容过短 ({len(text)} chars)"

        for lineno, line in enumerate(text.splitlines(), start=1):
            assert not _EMPTY_HEADING_RE.match(line), f"{stem}:{lineno} 存在空标题"

        spans = derive_heading_spans(text)
        assert len(spans) >= 4, f"{stem}: 有效标题区间过少 ({len(spans)})"
        for heading_path, span in spans.items():
            assert heading_path.strip(), f"{stem}: 存在空白 heading_path"
            assert 0 <= span.start < span.end <= len(text), f"{stem}: 区间越界 {heading_path}"

        splitter = MarkdownStructuredSplitter(document_id=stem)
        pieces = splitter.split(text)
        assert len(pieces) >= 3, f"{stem}: 结构化切块数量过少 ({len(pieces)})"
        for piece in pieces:
            assert piece.text.strip(), f"{stem}: 存在空白切片"
            hp = str(piece.metadata.get("heading_path") or "")
            assert hp.strip(), f"{stem}: 切片缺少 heading_path"
            assert str(piece.metadata.get("section_id") or "").strip(), (
                f"{stem}: 切片缺少 section_id"
            )


def test_part1_cross_references_and_adversarial_hooks_are_consistent() -> None:
    """核验同构型号编码、版本演进、故障→CAB 串行引用链路与废止旧规标注一致性。"""
    corpus = load_corpus(CORPUS_HARD_DIR)

    model_error_prefixes = {
        "hw_ng410_manual": ("NG-410", "NG-E41"),
        "hw_ng420_manual": ("NG-420", "NG-E42"),
        "hw_ng420pro_manual": ("NG-420 Pro", "NG-E43"),
        "hw_ng510_manual": ("NG-510", "NG-E51"),
        "hw_ng520_manual": ("NG-520", "NG-E52"),
    }
    for stem, (model_label, err_prefix) in model_error_prefixes.items():
        text = corpus[stem]
        assert model_label in text, f"{stem}: 缺少型号标识 {model_label}"
        assert err_prefix in text, f"{stem}: 缺少专属故障码前缀 {err_prefix}"

    # 10 份故障复盘均须包含事件编号、告警码、责任角色码与有效 CAB 决策交叉引用
    valid_cab_ids = {f"CAB-2025-{idx:02d}" for idx in range(1, 10)}
    for idx in range(1, 11):
        stem = f"inc_2025_{idx:02d}"
        text = corpus[stem]
        assert f"INC-2025-{idx:02d}" in text, f"{stem}: 缺少事件编号"
        assert re.search(r"ALM-[A-Z]+-\d{4}", text), f"{stem}: 缺少告警编号"
        assert re.search(r"(?:SRE|OPS|SEC|APP)-[A-Z]+-\d{2}", text), (
            f"{stem}: 缺少责任团队/角色编码"
        )
        referenced_cabs = set(re.findall(r"CAB-2025-\d{2}", text))
        assert referenced_cabs & valid_cab_ids, f"{stem}: 缺少有效 CAB-2025-XX 决策引用"

    # 9 份 CAB 纪要均须包含自身决策编号、被替代旧决策与故障或政策引用
    for idx in range(1, 10):
        stem = f"min_cab_{idx:02d}"
        text = corpus[stem]
        assert f"CAB-2025-{idx:02d}" in text, f"{stem}: 缺少自身 CAB 决策编号"
        assert re.search(r"CAB-202[34]-\d{2}", text), f"{stem}: 缺少被替代的旧版 CAB 编号"
        assert re.search(r"INC-2025-\d{2}", text), f"{stem}: 缺少关联故障事件编号"

    # 全部废止旧版政策必须显式标注已废止与替代说明，避免对抗题产生歧义
    deprecated_stems = [
        *(f"pol_{domain}_deprecated_2023" for domain in POLICY_DOMAINS),
        "pol_billing_deprecated_2024",
    ]
    for stem in deprecated_stems:
        text = corpus[stem]
        assert "已废止" in text, f"{stem}: 废止旧规必须显式声明「已废止」"
        assert "替代" in text, f"{stem}: 废止旧规必须指明替代现行版本"


def test_golden_v1_frozen_assets_remain_untouched() -> None:
    """Part 1 语料建设不得修改 golden-v1 冻结语料与基线。"""
    result = check_frozen(root=REPO_ROOT)
    assert result.ok, (
        f"冻结资产发生变化: missing={result.missing}, "
        f"changed={result.changed}, extra={result.extra}"
    )
