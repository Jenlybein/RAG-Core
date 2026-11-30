"""从已校验可见的知识库行构造中性领域语境（供查询改写与查询分解共用）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def format_kb_context(kbs: Sequence[Any]) -> str | None:
    """把涉及的知识库按 ``名称（描述）`` 拼成一句中性领域语境；全为空时返回 ``None``。

    同时被 ``rag_service.retrieve``（查询改写提示）与 ``decompose_gate.decompose_retrieve``
    （查询分解上下文）使用，保持两处格式口径唯一。
    """

    parts: list[str] = []
    for kb in kbs:
        name = (getattr(kb, "name", None) or "").strip()
        description = (getattr(kb, "description", None) or "").strip()
        if name and description:
            parts.append(f"{name}（{description}）")
        elif name or description:
            parts.append(name or description)
    return "；".join(parts) or None


__all__ = ["format_kb_context"]
