"""评测数据集加载、原文区间派生与离线校验（ADR-0038）。"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.eval.scoring import (
    EXCLUDED_QUESTION_TYPES,
    AnswerUnit,
    CharSpan,
)

_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)$")

#: 语料加载器支持的源文件后缀集合（纯 ``.md`` 目录走零解析直读快路径）。
SUPPORTED_CORPUS_EXTENSIONS: frozenset[str] = frozenset(
    {".md", ".pdf", ".docx", ".html", ".htm", ".txt"}
)


@dataclass(frozen=True, slots=True)
class EvalQuestion:
    """单道评测题（已绑定金标答案单元与可选陷阱单元）。"""

    id: str
    type: str
    query: str
    relevant: tuple[AnswerUnit, ...]
    trap: tuple[AnswerUnit, ...] = ()
    note: str = ""
    slice: str = ""


@dataclass(frozen=True, slots=True)
class EvalDataset:
    """已校验的评测数据集。"""

    k: int
    questions: tuple[EvalQuestion, ...]
    corpus_hash: str = ""


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """数据集离线校验结果。"""

    problems: list[str]
    warnings: list[str]
    stats: dict[str, Any]

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "problems": self.problems,
            "warnings": self.warnings,
            "stats": self.stats,
        }


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def load_corpus(corpus_dir: Path) -> dict[str, str]:
    """读取目录下所有受支持格式语料（``.md`` / ``.pdf`` / ``.docx`` / ``.html`` / ``.txt``）并归一化为 LF Markdown。

    - 纯 ``.md`` 目录走零解析直读快路径（保持 ``golden-v1`` 行为与 ``corpus_hash`` 逐字节不变）；
    - 存在非 ``.md`` 文件时，经生产文档解析器注册表解析（PDF 使用原生文本层抽取 ``ocr_mode="off"``）并归一化换行符；
    - 同目录下出现不同后缀但同 stem 的冲突文件时抛出 ``ValueError``。
    """
    if not corpus_dir.is_dir():
        raise FileNotFoundError(f"语料目录不存在: {corpus_dir}")

    matched_files = [
        path
        for path in sorted(corpus_dir.iterdir(), key=lambda p: p.name)
        if path.is_file() and path.suffix.lower() in SUPPORTED_CORPUS_EXTENSIONS
    ]

    seen_stems: dict[str, Path] = {}
    for path in matched_files:
        existing = seen_stems.get(path.stem)
        if existing is not None:
            raise ValueError(
                f"语料目录存在同 stem 多格式冲突: {path.stem!r} ({existing.name} vs {path.name})"
            )
        seen_stems[path.stem] = path

    if all(path.suffix.lower() == ".md" for path in matched_files):
        return {
            path.stem: _normalize_lf(path.read_text(encoding="utf-8"))
            for path in sorted(matched_files, key=lambda p: p.stem)
        }

    from app.providers.parsers import get_parser_registry

    registry = get_parser_registry(pdf_ocr_mode="off")
    corpus: dict[str, str] = {}
    for path in sorted(matched_files, key=lambda p: p.stem):
        if path.suffix.lower() == ".md":
            content = path.read_text(encoding="utf-8")
        else:
            parsed = registry.parse(path.read_bytes(), filename=path.name)
            content = parsed.content
        corpus[path.stem] = _normalize_lf(content)
    return corpus


def compute_corpus_hash(corpus: Mapping[str, str]) -> str:
    """计算语料内容寻址哈希（前 12 位，与 ``eval_gate.corpus_version`` 同口径）。"""
    digest = hashlib.sha256()
    for name in sorted(corpus):
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(corpus[name].encode("utf-8")).hexdigest().encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()[:12]


def derive_heading_spans(text: str) -> dict[str, CharSpan]:
    """从 Markdown 原文派生每个 ``heading_path`` 对应的字符区间 ``[start, end)``。

    规则与 ``MarkdownStructuredSplitter`` 对齐：
    - 忽略围栏代码块内部以 ``#`` 开头的行；
    - ``h1..h3`` 章节止于下一个 ``level <= 3`` 的标题；
    - ``h4+`` 子节止于下一个 ``level <= level`` 的标题；
    - 区间末尾剥除尾随空白与独立分隔线 ``---``。
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.splitlines(keepends=True)

    stack: list[tuple[int, str]] = []
    headings: list[tuple[int, str, int]] = []
    pos = 0
    inside_fence = False

    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("```"):
            inside_fence = not inside_fence
            pos += len(line)
            continue
        if not inside_fence:
            match = _HEADING_RE.match(line.rstrip("\n"))
            if match:
                level = len(match.group(1))
                title = match.group(2).strip()
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, title))
                heading_path = " > ".join(name for _, name in stack)
                headings.append((level, heading_path, pos))
        pos += len(line)

    spans: dict[str, CharSpan] = {}
    doc_len = len(normalized)
    for idx, (level, heading_path, start) in enumerate(headings):
        stop_level = max(level, 3)
        raw_end = doc_len
        for next_level, _next_hp, next_start in headings[idx + 1 :]:
            if next_level <= stop_level:
                raw_end = next_start
                break
        end = raw_end
        while end > start and normalized[end - 1].isspace():
            end -= 1
        if end > start:
            spans[heading_path] = CharSpan(start, end)
    return spans


def calibrate_questions_payload(
    payload: Mapping[str, Any],
    corpus: Mapping[str, str],
) -> dict[str, Any]:
    """根据 ``(document, heading_path)`` 自动补齐 ``start`` / ``end``，保留全部既有字段。"""
    calibrated = copy.deepcopy(dict(payload))
    spans_by_doc = {doc: derive_heading_spans(text) for doc, text in corpus.items()}

    questions = calibrated.get("questions")
    if not isinstance(questions, list):
        raise ValueError("questions 必须是非空列表")

    for item in questions:
        qid = str(item.get("id") or "")
        for field_name in ("relevant", "trap"):
            entries = item.get(field_name)
            if not entries:
                continue
            for entry in entries:
                doc = str(entry.get("document") or "")
                hp = str(entry.get("heading_path") or "")
                if doc not in spans_by_doc:
                    raise ValueError(f"{qid}: {field_name} 引用了不存在的文档 {doc!r}")
                doc_spans = spans_by_doc[doc]
                if hp not in doc_spans:
                    raise ValueError(
                        f"{qid}: {field_name} 在文档 {doc!r} 中找不到 heading_path={hp!r}"
                    )
                span = doc_spans[hp]
                entry["start"] = span.start
                entry["end"] = span.end
    return calibrated


def _validate_span_entries(
    qid: str,
    field_label: str,
    entries: list[Any],
    corpus: Mapping[str, str],
    problems: list[str],
) -> list[tuple[str, int, int]]:
    parsed: list[tuple[str, int, int]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            problems.append(f"{qid}: {field_label}条目必须是对象")
            continue
        doc = str(entry.get("document") or "")
        if not doc or doc not in corpus:
            problems.append(f"{qid}: {field_label}文档不存在 -> {doc!r}")
            continue
        start = entry.get("start")
        end = entry.get("end")
        if (
            not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(end, int)
            or isinstance(end, bool)
        ):
            problems.append(f"{qid}: {field_label}缺少整数字符区间 start/end -> doc={doc!r}")
            continue
        doc_len = len(corpus[doc])
        if start < 0 or end <= start or end > doc_len:
            problems.append(
                f"{qid}: {field_label}字符区间越界 [{start}, {end})，文档 {doc!r} 长度 {doc_len}"
            )
            continue
        parsed.append((doc, start, end))
    return parsed


def validate_dataset(
    payload: Mapping[str, Any],
    corpus: Mapping[str, str],
    *,
    top_k_max: int = 50,
) -> ValidationReport:
    """离线校验评测集结构、题型规则与原文字符区间合法性。"""
    problems: list[str] = []
    warnings: list[str] = []
    c_hash = compute_corpus_hash(corpus)

    questions = payload.get("questions")
    if not isinstance(questions, list) or not questions:
        return ValidationReport(
            problems=["questions 为空：题库里一道题都没有"],
            warnings=[],
            stats={
                "questions": 0,
                "answerable": 0,
                "gate": 0,
                "labels": 0,
                "excluded": {},
                "corpus_hash": c_hash,
            },
        )

    k = payload.get("k")
    if not isinstance(k, int) or isinstance(k, bool) or not 1 <= k <= top_k_max:
        problems.append(f"k 必须是 1..{top_k_max} 的整数，实际 {k!r}")

    seen_ids: set[str] = set()
    excluded: Counter[str] = Counter()
    labels_total = 0
    answerable = 0
    gate_count = 0
    seen_signatures: dict[tuple[str, tuple[tuple[str, int, int], ...]], str] = {}

    for item in questions:
        if not isinstance(item, Mapping):
            problems.append("存在非对象格式的题目条目")
            continue
        qid = str(item.get("id") or "")
        if not qid:
            problems.append("有一道题没有 id")
            continue
        if qid in seen_ids:
            problems.append(f"{qid}: id 重复")
        seen_ids.add(qid)

        type_name = str(item.get("type") or "")
        if not type_name:
            problems.append(f"{qid}: 缺 type 字段")
        raw_slice = item.get("slice")
        if raw_slice is not None and not isinstance(raw_slice, str):
            problems.append(f"{qid}: slice 必须是字符串")
        query = str(item.get("query") or "")
        if not query.strip():
            problems.append(f"{qid}: query 为空")

        relevant = list(item.get("relevant") or [])
        traps = list(item.get("trap") or [])
        if type_name in ("absent", "no_content"):
            if relevant:
                problems.append(f"{qid}: {type_name} 题不该有标注")
        elif not relevant:
            problems.append(f"{qid}: 非 absent/no_content 题必须有至少一条标注")
        else:
            answerable += 1
            if type_name not in EXCLUDED_QUESTION_TYPES:
                gate_count += 1
        if type_name in EXCLUDED_QUESTION_TYPES:
            excluded[type_name] += 1

        rel_spans = _validate_span_entries(qid, "标注", relevant, corpus, problems)
        trap_spans = _validate_span_entries(qid, "陷阱", traps, corpus, problems)
        labels_total += len(relevant)

        for trap_span in trap_spans:
            if trap_span in rel_spans:
                problems.append(f"{qid}: 陷阱与金标指向同一区间 {trap_span}")

        signature = (query, tuple(rel_spans))
        if query and signature in seen_signatures:
            warnings.append(f"{qid} 与 {seen_signatures[signature]} 共享同一问句与区间标注")
        seen_signatures.setdefault(signature, qid)

    return ValidationReport(
        problems=problems,
        warnings=warnings,
        stats={
            "questions": len(questions),
            "answerable": answerable,
            "gate": gate_count,
            "labels": labels_total,
            "excluded": dict(sorted(excluded.items())),
            "corpus_hash": c_hash,
        },
    )


def load_dataset(
    questions_path: Path,
    corpus_dir: Path | None = None,
    *,
    corpus: Mapping[str, str] | None = None,
) -> EvalDataset:
    """加载评测集 JSON；若提供 ``corpus`` 或 ``corpus_dir`` 则先执行区间与结构校验。"""
    payload = json.loads(questions_path.read_text(encoding="utf-8"))
    c_hash = ""
    resolved_corpus: Mapping[str, str] | None = corpus
    if resolved_corpus is None and corpus_dir is not None:
        resolved_corpus = load_corpus(corpus_dir)
    if resolved_corpus is not None:
        report = validate_dataset(payload, resolved_corpus)
        if not report.ok:
            raise ValueError("数据集校验失败: " + "; ".join(report.problems))
        c_hash = str(report.stats["corpus_hash"])

    questions: list[EvalQuestion] = []
    for item in payload["questions"]:
        relevant = tuple(
            AnswerUnit(
                document=str(entry["document"]),
                start=int(entry["start"]),
                end=int(entry["end"]),
                heading_path=str(entry.get("heading_path") or ""),
            )
            for entry in item.get("relevant", [])
        )
        trap = tuple(
            AnswerUnit(
                document=str(entry["document"]),
                start=int(entry["start"]),
                end=int(entry["end"]),
                heading_path=str(entry.get("heading_path") or ""),
            )
            for entry in item.get("trap", [])
        )
        questions.append(
            EvalQuestion(
                id=str(item["id"]),
                type=str(item["type"]),
                query=str(item["query"]),
                relevant=relevant,
                trap=trap,
                note=str(item.get("note") or ""),
                slice=str(item.get("slice") or ""),
            )
        )
    return EvalDataset(
        k=int(payload["k"]),
        questions=tuple(questions),
        corpus_hash=c_hash,
    )


def compute_dataset_fingerprint(payload: Mapping[str, Any]) -> str:
    """对题库内容生成确定性短指纹（SHA-256 前 16 位）。

    覆盖题库中每道题的核心语义字段（id、query/question、type、slice、relevant、trap、
    reference/answer、note）以及评测截断 k，按 id 排序后规范化序列化，确保任意删题、加题
    或修改金标/参考答案都会立即改变指纹。
    """

    raw_questions = payload.get("questions") if isinstance(payload, Mapping) else None
    normalized_questions: list[dict[str, Any]] = []
    if isinstance(raw_questions, list):
        for item in raw_questions:
            if not isinstance(item, Mapping):
                continue
            normalized_questions.append(
                {
                    "id": str(item.get("id") or ""),
                    "query": str(item.get("query") or item.get("question") or ""),
                    "type": str(item.get("type") or ""),
                    "slice": str(item.get("slice") or ""),
                    "relevant": item.get("relevant") or [],
                    "trap": item.get("trap") or [],
                    "reference": str(item.get("reference") or item.get("answer") or ""),
                    "note": str(item.get("note") or ""),
                }
            )
    normalized_questions.sort(key=lambda entry: entry["id"])
    canonical = {
        "k": int(payload.get("k") or 5) if isinstance(payload, Mapping) else 5,
        "questions": normalized_questions,
    }
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()[:16]


def bump_dataset_version(version: str | None) -> str:
    """递增题库语义版本号（如 ``v1 -> v2``、``v3 -> v4``）。"""

    raw = (version or "v1").strip()
    match = re.match(r"^v(\d+)$", raw, flags=re.IGNORECASE)
    if match:
        return f"v{int(match.group(1)) + 1}"
    return f"{raw}.1" if raw else "v2"
