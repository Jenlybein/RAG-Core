"""hard-distractor-v1 独立资产完整性 SHA-256 守卫（与 golden-v1 冻结守卫完全解耦）。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.eval_manifest import REPO_ROOT

#: 独立于 golden-v1（eval/frozen-assets.sha256.json）的资产哈希清单相对路径。
HARD_ASSETS_MANIFEST_REL = Path("eval/hard-assets.sha256.json")

#: 受守护的高干扰多格式语料目录（相对仓库根）。
HARD_CORPUS_DIR_REL = "eval/corpus_hard"

#: 受守护的题库与 Suite R 用例集文件（相对仓库根）。
HARD_EXTRA_FILES: tuple[str, ...] = (
    "eval/questions_hard.json",
    "eval/suite_r_hard.json",
)

#: 文本类文件扩展名：统一将 CRLF 折成 LF 后计算 SHA-256，消除 Windows core.autocrlf 误报。
#: 二进制文件（如 .pdf / .docx）一律按原始字节计算 SHA-256，绝不改写字节流。
TEXT_ASSET_EXTENSIONS: frozenset[str] = frozenset({".md", ".html", ".htm", ".txt", ".json"})


@dataclass(frozen=True, slots=True)
class AssetIntegrityCheck:
    """资产完整性对账结果：缺失 / 篡改 / 多余文件分开报告。"""

    checked: int
    missing: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not (self.missing or self.changed or self.extra)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "checked": self.checked,
            "missing": list(self.missing),
            "changed": list(self.changed),
            "extra": list(self.extra),
        }


def compute_asset_sha256(path: Path) -> str:
    """计算单个受守护资产的确定性 SHA-256：文本文件做 LF 归一化，二进制文件取原始字节。"""
    raw = path.read_bytes()
    if path.suffix.lower() in TEXT_ASSET_EXTENSIONS:
        raw = raw.replace(b"\r\n", b"\n")
    return hashlib.sha256(raw).hexdigest()


def collect_hard_assets(root: Path | None = None) -> dict[str, str]:
    """收集 ``eval/corpus_hard/`` 全量文件及 ``questions_hard.json`` / ``suite_r_hard.json`` 的 SHA-256。"""
    base_root = root or REPO_ROOT
    files: dict[str, str] = {}

    corpus_dir = base_root / HARD_CORPUS_DIR_REL
    if corpus_dir.is_dir():
        for path in sorted(corpus_dir.rglob("*"), key=lambda p: p.as_posix()):
            if path.is_file():
                rel = path.relative_to(base_root).as_posix()
                files[rel] = compute_asset_sha256(path)

    for rel_str in HARD_EXTRA_FILES:
        extra_path = base_root / rel_str
        if extra_path.is_file():
            files[rel_str] = compute_asset_sha256(extra_path)

    return dict(sorted(files.items()))


def render_hard_assets_manifest(root: Path | None = None) -> dict[str, Any]:
    """生成无时间戳的确定性 ``eval/hard-assets.sha256.json`` 清单载荷。"""
    return {
        "_readme": [
            "hard-distractor-v1 独立资产完整性 SHA-256 指纹清单（#258），与 golden-v1 的",
            "eval/frozen-assets.sha256.json 完全解耦。",
            "",
            "哈希口径：文本文件（.md / .html / .txt / .json）将 CRLF 归一化为 LF 后取 SHA-256；",
            "二进制文件（.pdf / .docx）直接对原始字节取 SHA-256。",
            "",
            "离线校验：uv run python -m app.eval check-hard-assets",
            "确需更新：uv run python -m app.eval freeze-hard-assets --write",
        ],
        "dataset_id": "hard-distractor-v1",
        "files": collect_hard_assets(root),
    }


def check_hard_assets(
    *,
    root: Path | None = None,
    manifest_path: Path | None = None,
) -> AssetIntegrityCheck:
    """将工作区 ``hard-distractor-v1`` 资产与哈希清单逐条对账。"""
    base_root = root or REPO_ROOT
    path = manifest_path or (base_root / HARD_ASSETS_MANIFEST_REL)
    if not path.is_file():
        raise FileNotFoundError(
            f"缺少 hard-distractor-v1 哈希清单: {path}；请先运行 "
            "`uv run python -m app.eval freeze-hard-assets --write`"
        )

    payload = json.loads(path.read_text(encoding="utf-8"))
    reference_raw = payload.get("files")
    if not isinstance(reference_raw, dict):
        raise ValueError(f"哈希清单缺少有效的 files 映射: {path}")
    reference: dict[str, str] = {str(k): str(v) for k, v in reference_raw.items()}
    actual = collect_hard_assets(base_root)

    missing: list[str] = []
    changed: list[str] = []
    for key, expected_digest in sorted(reference.items()):
        if key not in actual:
            missing.append(key)
        elif actual[key] != expected_digest:
            changed.append(key)
    extra = sorted(key for key in actual if key not in reference)

    return AssetIntegrityCheck(
        checked=len(reference),
        missing=tuple(missing),
        changed=tuple(changed),
        extra=tuple(extra),
    )
