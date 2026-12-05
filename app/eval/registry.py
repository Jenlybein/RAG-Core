"""只读内置评测集注册表：按 ``dataset_id`` 路由语料目录、题库路径与中性知识库描述（ADR-0037 / #255）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from app.services.eval_manifest import REPO_ROOT

#: 评测隔离知识库默认采用真实中性的业务域名称与描述，贴近生产租户用法，不泄露具体题目或答案。
DEFAULT_EVAL_KB_NAME = "企业产品与运维知识库"
DEFAULT_EVAL_KB_DESCRIPTION = (
    "涵盖硬件产品型号与规格、售后故障码与退换修政策、计费账务与SLA条款、"
    "部署实施、变更发布与值班排障、安全合规及接口配置说明"
)

HARD_DISTRACTOR_KB_NAME = "企业综合产品、制度与技术运维知识库"
HARD_DISTRACTOR_KB_DESCRIPTION = (
    "涵盖多代硬件产品型号与规格手册、企业规章制度与流程变更记录、"
    "客户服务与SLA标准、系统排障手册、合规审计及多格式业务文档"
)

#: 默认内置评测集 ID（保持 golden-v1 回归基线行为不变）。
DEFAULT_BUILTIN_DATASET_ID = "golden-v1"


@dataclass(frozen=True, slots=True)
class BuiltinDatasetSpec:
    """单个只读内置评测集的静态规格。"""

    dataset_id: str
    name: str
    version: str
    corpus_dir: Path
    questions_path: Path
    kb_name: str
    kb_description: str
    description_template: str = "仓库内置评测集（{question_count} 题，跨粒度区间重叠判据）"
    suite_r_cases_path: Path | None = None
    track: str = "standard"

    def is_available(self) -> bool:
        """检查语料目录与题库文件是否均已就绪。"""
        return self.questions_path.is_file() and self.corpus_dir.is_dir()

    def format_description(self, question_count: int) -> str:
        return self.description_template.format(question_count=question_count)


_BUILTIN_DATASET_SPECS: dict[str, BuiltinDatasetSpec] = {
    "golden-v1": BuiltinDatasetSpec(
        dataset_id="golden-v1",
        name="黄金评测集 (golden-v1)",
        version="v1",
        corpus_dir=REPO_ROOT / "eval" / "corpus",
        questions_path=REPO_ROOT / "eval" / "questions.json",
        kb_name=DEFAULT_EVAL_KB_NAME,
        kb_description=DEFAULT_EVAL_KB_DESCRIPTION,
        description_template="仓库内置黄金评测集（{question_count} 题，跨粒度区间重叠判据）",
        suite_r_cases_path=None,
    ),
    "hard-distractor-v1": BuiltinDatasetSpec(
        dataset_id="hard-distractor-v1",
        name="高干扰多格式评测集 (hard-distractor-v1)",
        version="v3",
        corpus_dir=REPO_ROOT / "eval" / "corpus_hard",
        questions_path=REPO_ROOT / "eval" / "questions_hard.json",
        kb_name=HARD_DISTRACTOR_KB_NAME,
        kb_description=HARD_DISTRACTOR_KB_DESCRIPTION,
        description_template=(
            "仓库内置高干扰多格式强化压测评测集 v3"
            "（114 篇多格式与同域干扰语料，{question_count} 题，跨粒度区间重叠、改写反作弊特攻、多跳推理与对抗拦截判据）"
        ),
        suite_r_cases_path=REPO_ROOT / "eval" / "suite_r_hard.json",
        track="standard",
    ),
    "ragas-complex-v1": BuiltinDatasetSpec(
        dataset_id="ragas-complex-v1",
        name="RAGAS 复杂语义评测集 (ragas-complex-v1)",
        version="v2",
        corpus_dir=REPO_ROOT / "eval" / "corpus",
        questions_path=REPO_ROOT / "eval" / "ragas_complex.json",
        kb_name=DEFAULT_EVAL_KB_NAME,
        kb_description=DEFAULT_EVAL_KB_DESCRIPTION,
        description_template="RAGAS 四维语义评测专用复杂题库（{question_count} 题，21 篇标准语料，含金标 Reference 参考答案）",
        suite_r_cases_path=None,
        track="ragas",
    ),
    "ragas-hard-v1": BuiltinDatasetSpec(
        dataset_id="ragas-hard-v1",
        name="RAGAS 高干扰复杂语义评测集 (ragas-hard-v1)",
        version="v1",
        corpus_dir=REPO_ROOT / "eval" / "corpus_hard",
        questions_path=REPO_ROOT / "eval" / "ragas_hard.json",
        kb_name=HARD_DISTRACTOR_KB_NAME,
        kb_description=HARD_DISTRACTOR_KB_DESCRIPTION,
        description_template=(
            "RAGAS 四维语义高干扰压测题库"
            "（114 篇多格式与同域干扰语料，{question_count} 题，覆盖改写去噪、跨文档分解、2–3 跳顺序多跳与对抗陷阱，含金标 Reference）"
        ),
        suite_r_cases_path=None,
        track="ragas",
    ),
}

#: 只读内置评测集映射（按注册顺序保序）。
BUILTIN_DATASETS: Mapping[str, BuiltinDatasetSpec] = MappingProxyType(_BUILTIN_DATASET_SPECS)


def get_builtin_dataset(dataset_id: str) -> BuiltinDatasetSpec | None:
    """按 ``dataset_id`` 查找内置评测集规格；未知 ID 返回 ``None``。"""
    return BUILTIN_DATASETS.get(dataset_id)


def list_builtin_datasets(*, only_available: bool = True) -> tuple[BuiltinDatasetSpec, ...]:
    """列出已注册的内置评测集；默认仅返回磁盘资产已就绪的条目。"""
    specs = tuple(BUILTIN_DATASETS.values())
    if not only_available:
        return specs
    return tuple(spec for spec in specs if spec.is_available())


def _resolve_path_or_ref(raw_ref: Any) -> Path | None:
    if not isinstance(raw_ref, str):
        return None
    cleaned = raw_ref.strip()
    if not cleaned:
        return None
    builtin = get_builtin_dataset(cleaned)
    if builtin is not None:
        return builtin.corpus_dir
    allowed_root = (REPO_ROOT / "eval").resolve()
    candidate = Path(cleaned)
    resolved = (candidate if candidate.is_absolute() else (REPO_ROOT / candidate)).resolve()
    if not resolved.is_relative_to(allowed_root):
        raise ValueError(f"非法语料引用路径（超出允许目录 eval/）: {cleaned!r}")
    return resolved


def resolve_corpus_dir(
    dataset_id: str,
    *,
    config_snapshot: Mapping[str, Any] | None = None,
    validation_stats: Mapping[str, Any] | None = None,
) -> Path:
    """按 ``dataset_id`` 解析语料目录：内置注册表优先，其次 ``config_snapshot`` / ``validation_stats``，最终回落 ``golden-v1``。"""
    builtin = get_builtin_dataset(dataset_id)
    if builtin is not None:
        return builtin.corpus_dir

    for mapping in (config_snapshot, validation_stats):
        if not isinstance(mapping, Mapping):
            continue
        for key in ("corpus_dir", "corpus_ref"):
            resolved = _resolve_path_or_ref(mapping.get(key))
            if resolved is not None:
                return resolved

    default_spec = BUILTIN_DATASETS[DEFAULT_BUILTIN_DATASET_ID]
    return default_spec.corpus_dir


def resolve_kb_profile(dataset_id: str) -> tuple[str, str]:
    """返回指定评测集对应的中性业务域知识库 ``(name, description)``。"""
    builtin = get_builtin_dataset(dataset_id)
    if builtin is not None:
        return builtin.kb_name, builtin.kb_description
    return DEFAULT_EVAL_KB_NAME, DEFAULT_EVAL_KB_DESCRIPTION
