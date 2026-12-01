"""评测子系统共享辅助函数：阶段键归一化与指标格式化。"""

from __future__ import annotations

VALID_STAGE_KEYS: tuple[str, ...] = (
    "stage0",
    "stage1",
    "stage2",
    "stage3",
    "stage4",
    "stage5",
    "stage6",
)


def normalize_stage_key(stage: str) -> str:
    """将阶段标识（如 ``'0'`` / ``'Stage-1'`` / ``'stage_2'``）归一化为 ``stage0`` ~ ``stage6``。"""
    key = stage.strip().lower().replace("-", "").replace("_", "")
    if key.isdigit():
        key = f"stage{key}"
    if key not in VALID_STAGE_KEYS:
        raise ValueError(
            f"不支持的评测阶段 {stage!r}，当前支持: {', '.join(VALID_STAGE_KEYS)}"
        )
    return key


def format_metric(value: float | None, *, digits: int = 4, missing: str = "N/A") -> str:
    """将指标数值格式化为固定小数位字符串，缺失时返回 ``missing``（默认 ``'N/A'``）。"""
    if value is None:
        return missing
    return f"{value:.{digits}f}"


def format_delta(value: float | None, *, digits: int = 4, missing: str = "N/A") -> str:
    """将指标差值（Δ）格式化为带正负号的字符串，缺失时返回 ``missing``（默认 ``'N/A'``）。"""
    if value is None:
        return missing
    sign = "+" if value > 0 else ""
    return f"{sign}{value:.{digits}f}"
