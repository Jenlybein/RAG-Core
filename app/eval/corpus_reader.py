"""评测只读语料单篇按需读取与正文片段动态截取（ADR-0012）。

支持 ``app.eval.dataset.SUPPORTED_CORPUS_EXTENSIONS`` 中的全部格式
（``.md`` / ``.txt`` / ``.pdf`` / ``.docx`` / ``.html``）：
- ``.md`` / ``.txt`` 直接按 UTF-8 读取并做 LF 归一化；
- ``.pdf`` / ``.docx`` / ``.html`` 复用生产文档解析器注册表（``pdf_ocr_mode="off"``）
  并做 LF 归一化，与 :func:`app.eval.dataset.load_corpus` 保持 **100% 一致的字符 offset**。
- 进程内以 ``(resolved_path, st_mtime_ns, st_size)`` 为键做线程安全 LRU 缓存，
  不写任何临时磁盘副本，也不把语料原文写入 PostgreSQL。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
import threading
from typing import Any

from app.eval.dataset import SUPPORTED_CORPUS_EXTENSIONS
from app.eval.registry import get_builtin_dataset
from app.services.eval_manifest import REPO_ROOT

DEFAULT_CORPUS_DIR = REPO_ROOT / "eval" / "corpus"

_CACHE_MAX_ENTRIES = 256
_cache_lock = threading.Lock()
_doc_cache: OrderedDict[tuple[str, int, int], str] = OrderedDict()


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def clear_corpus_doc_cache() -> None:
    """清空进程内单篇语料 LRU 缓存（供单元测试或运维自检使用）。"""

    with _cache_lock:
        _doc_cache.clear()


def resolve_corpus_dir(dataset_id: str | None) -> Path | None:
    """按评测集 ID 定位只读语料目录。"""

    if dataset_id:
        spec = get_builtin_dataset(dataset_id)
        if spec is not None and spec.corpus_dir.is_dir():
            return spec.corpus_dir
    if DEFAULT_CORPUS_DIR.is_dir():
        return DEFAULT_CORPUS_DIR
    return None


def _find_corpus_file(corpus_dir: Path, doc_stem: str) -> Path | None:
    """按 stem 在语料目录内定位唯一受支持文件，拒绝路径穿越。"""

    clean = str(doc_stem or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        return None
    root = corpus_dir.resolve()
    # 先尝试直接匹配受支持扩展名（大多数场景为 .md，O(1) stat）
    for ext in (".md", ".txt", ".pdf", ".docx", ".html"):
        candidate = (corpus_dir / f"{clean}{ext}").resolve()
        if candidate.parent == root and candidate.is_file():
            return candidate
    # 若调用方传入了带扩展名的文件名（兜底兼容）
    direct = (corpus_dir / clean).resolve()
    if (
        direct.parent == root
        and direct.is_file()
        and direct.suffix.lower() in SUPPORTED_CORPUS_EXTENSIONS
    ):
        return direct
    # 兜底处理大写扩展名（如 .PDF / .MD）
    for entry in corpus_dir.iterdir():
        if (
            entry.is_file()
            and entry.stem == clean
            and entry.suffix.lower() in SUPPORTED_CORPUS_EXTENSIONS
        ):
            return entry.resolve()
    return None


def read_corpus_file_text(file_path: Path) -> str | None:
    """读取或解析单篇语料文件并命中 ``(path, mtime_ns, size)`` LRU 缓存。"""

    try:
        st = file_path.stat()
    except OSError:
        return None
    key = (str(file_path), st.st_mtime_ns, st.st_size)

    with _cache_lock:
        cached = _doc_cache.get(key)
        if cached is not None:
            _doc_cache.move_to_end(key)
            return cached

    suffix = file_path.suffix.lower()
    try:
        if suffix in (".md", ".txt"):
            content = file_path.read_text(encoding="utf-8")
        elif suffix in SUPPORTED_CORPUS_EXTENSIONS:
            from app.providers.parsers import get_parser_registry

            registry = get_parser_registry(pdf_ocr_mode="off")
            parsed = registry.parse(file_path.read_bytes(), filename=file_path.name)
            content = parsed.content
        else:
            return None
    except Exception:  # noqa: BLE001
        return None

    normalized = _normalize_lf(content)
    with _cache_lock:
        _doc_cache[key] = normalized
        _doc_cache.move_to_end(key)
        while len(_doc_cache) > _CACHE_MAX_ENTRIES:
            _doc_cache.popitem(last=False)
    return normalized


def read_corpus_doc_text(dataset_id: str | None, doc_stem: str) -> str | None:
    """按需读取指定评测集内单篇文档的归一化全文。"""

    corpus_dir = resolve_corpus_dir(dataset_id)
    if corpus_dir is None:
        return None
    file_path = _find_corpus_file(corpus_dir, doc_stem)
    if file_path is None:
        return None
    return read_corpus_file_text(file_path)


def load_corpus_docs_for_case(
    dataset_id: str | None, doc_stems: Iterable[str]
) -> dict[str, str]:
    """仅读取单道展开题目实际引用到的若干篇语料（通常 1~5 篇）。"""

    corpus_dir = resolve_corpus_dir(dataset_id)
    if corpus_dir is None:
        return {}
    texts: dict[str, str] = {}
    seen: set[str] = set()
    for raw_stem in doc_stems:
        stem = str(raw_stem or "").strip()
        if not stem or stem in seen:
            continue
        seen.add(stem)
        file_path = _find_corpus_file(corpus_dir, stem)
        if file_path is None:
            continue
        content = read_corpus_file_text(file_path)
        if content is not None:
            texts[stem] = content
    return texts


def slice_text_excerpt(
    full_text: str | None, start: Any, end: Any, *, max_len: int = 500
) -> str | None:
    """按字符区间 ``[start, end)`` 从归一化全文截取预览片段。"""

    if not full_text:
        return None
    try:
        s_idx = max(0, int(start))
        e_idx = min(len(full_text), int(end))
    except (TypeError, ValueError):
        return None
    if e_idx <= s_idx:
        return None
    snippet = full_text[s_idx:e_idx].strip()
    if not snippet:
        return None
    if len(snippet) > max_len:
        return snippet[:max_len] + "…"
    return snippet


def slice_corpus_excerpt(
    dataset_id: str | None,
    doc_stem: str,
    start: Any,
    end: Any,
    *,
    max_len: int = 500,
) -> str | None:
    """按需读取单篇文档并截取 ``[start, end)`` 预览。"""

    return slice_text_excerpt(
        read_corpus_doc_text(dataset_id, doc_stem),
        start,
        end,
        max_len=max_len,
    )
