"""表 1：knowledge_bases —— 文档的归属容器，也是检索的范围单位。

切块配置（策略 / 白名单 / 窗口）挂在这里而不是文档上：同一个库里混用两种
切法会让片长分布不一致，检索时「片长」会变成与内容无关的排序因素。

解析层统一将所有受支持的非 Markdown 格式规范化为 Markdown（#234 / ADR-0014 修订），
因此 ``structure`` 与 ``size`` 两种切块策略默认均放行全部五种已支持格式，用户仍可按
知识库需要显式收窄 ``allowed_formats`` 白名单。
"""

from datetime import datetime
from typing import Final, Literal, Sequence

from sqlalchemy import CheckConstraint, DateTime, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, now

SplitStrategy = Literal["structure", "size"]
FormatKind = Literal["markdown", "text", "docx", "pdf", "html"]

# 切块策略的合法取值。放在模型层而不是各处重复字面量：路由校验、索引期分支、
# 迁移里的 CHECK 约束都引用同一个来源。标注 Literal 是为了让 Pydantic 字段的
# 默认值不被 mypy 判成「str 赋给 Literal」。
SPLIT_STRUCTURE: Final[SplitStrategy] = "structure"
SPLIT_SIZE: Final[SplitStrategy] = "size"
SPLIT_STRATEGIES: Final[tuple[SplitStrategy, ...]] = (SPLIT_STRUCTURE, SPLIT_SIZE)

FORMAT_MARKDOWN: Final[FormatKind] = "markdown"

# 与解析器产出的 source_type 一一对应（markdown / text / docx / pdf / html）。
# 一一对应是刻意的：上传时拿 source_type 直接比对白名单，不需要中间映射表，
# 少一层就少一处会漂移的地方。
ALL_FORMATS: Final[tuple[FormatKind, ...]] = ("markdown", "text", "docx", "pdf", "html")

# 策略 → 白名单默认值（#234）：所有非 md 格式均在解析层规范化为 Markdown，
# 因此 structure 与 size 均默认五种全开；值类型写成 tuple[str, ...] 供调用方统一按 list[str] 处理。
DEFAULT_FORMATS_BY_STRATEGY: Final[dict[str, tuple[str, ...]]] = {
    SPLIT_STRUCTURE: ALL_FORMATS,
    SPLIT_SIZE: ALL_FORMATS,
}

# 建库默认值。切块窗口的**长度单位是 token**（Qwen 分词，与 embedding 同口径），不是字符。
# 512 token ≈ 768–983 个汉字，与旧的 800 字符体感相当——数值是换算过的，
# 直接沿用 800 会让片长涨 1.5–1.9 倍。
DEFAULT_CHUNK_SIZE = 512

# 数值旋钮的范围。放模型层是为了让路由（Pydantic）与索引期兜底共用同一组边界，
# 避免两处各写一份然后慢慢漂移。
# 范围数值沿用的是**字符时代**的经验值：换成 token 后最小片约 312 汉字、
# 最大片约 3125 汉字。刻意没改数字——调参手感比绝对刻度的历史更重要。
MIN_CHUNK_SIZE = 200
MAX_CHUNK_SIZE = 2000

#: 知识库级切块重叠长度（token）的缺省值与下界。上界由 ``chunk_size`` 决定
#: （必须严格满足 ``0 <= chunk_overlap < chunk_size``，避免窗口无法前进）。
DEFAULT_CHUNK_OVERLAP = 50
MIN_CHUNK_OVERLAP = 0

#: 一个**节段**的字数上限（第 16 步 #207）：超长章节（h1～h3）会在片边界被切成若干段。
#: 下界 500 是为了不让一个「段」比几片还短（那样等于关掉折叠）；上界 10000
#: 是「再大就没有意义」的界线——它已经超过检索期那条硬上限的常识取值。
DEFAULT_SECTION_PART_MAX_CHARS = 2000
MIN_SECTION_PART_MAX_CHARS = 500
MAX_SECTION_PART_MAX_CHARS = 10000


class KnowledgeBase(Base):
    __tablename__ = "knowledge_bases"
    __table_args__ = (
        CheckConstraint(
            "split_strategy IN ('size', 'structure')",
            name="ck_knowledge_bases_split_strategy",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 切块策略是**知识库级**属性，建库时必须显式选择、没有默认值；
    # 两种策略均默认放行全部五种已支持格式（#234），允许按需收窄 allowed_formats。
    split_strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    # 允许上传的格式白名单。校验与默认补全由 resolve_formats 保证，**不在数据库
    # 加 CHECK**：JSONB 数组元素校验写进约束后报错不友好，也难表达去重与枚举提示。
    allowed_formats: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    # chunk_size 存在 settings 里，读取统一走 settings_of()。
    settings: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


def resolve_formats(strategy: str, formats: Sequence[str] | None) -> list[str]:
    """按策略补全并校验白名单；非法组合抛 ``ValueError``。

    建库时的唯一判定点：把请求补成最终值，并拒绝非法白名单。写成纯函数，是为了在
    没有数据库、没有 HTTP 的情况下也能把全部分支测完。

    ``structure`` 与 ``size`` 均默认全开五种格式（#234），也均允许按需收窄为任意非空
    去重子集；仍拒绝未知策略名、未知格式名、空白名单与重复项。
    """

    if strategy not in SPLIT_STRATEGIES:
        raise ValueError(f"未知的切块策略：{strategy}")
    if formats is None:
        return list(DEFAULT_FORMATS_BY_STRATEGY[strategy])

    unknown = [item for item in formats if item not in ALL_FORMATS]
    if unknown:
        raise ValueError(f"不支持的格式：{'、'.join(unknown)}")
    if len(set(formats)) != len(formats):
        raise ValueError("白名单里有重复的格式")
    if not formats:
        raise ValueError("白名单不能为空")

    return list(formats)


def formats_of(kb: KnowledgeBase | None) -> list[str]:
    """取该库允许的上传格式。

    无论 ``structure`` 还是 ``size`` 均按库上存储的 ``allowed_formats`` 过滤有效格式
    返回；若列为空或全为脏值，则回落到该策略的默认全开列表（与 ``settings_of`` 同一
    口径：配置被改坏时带着默认值继续，好过让整篇文档永远进不了库）。
    """

    strategy = (kb.split_strategy if kb is not None else None) or SPLIT_STRUCTURE
    if strategy not in DEFAULT_FORMATS_BY_STRATEGY:
        strategy = SPLIT_STRUCTURE
    raw = (kb.allowed_formats if kb is not None else None) or []
    formats: list[str] = [item for item in raw if item in ALL_FORMATS]
    if not formats:
        formats = list(DEFAULT_FORMATS_BY_STRATEGY[strategy])
    return formats


def build_params_of(kb: KnowledgeBase | None) -> dict[str, int | str]:
    """这一版索引**用哪些切块参数**构出来的（第 16 步 #207，#281 增补 ``chunk_overlap``）。

    只收「改了就必然要让索引重建」的那几项：策略、片大小、切块重叠、节段上限。名称 / 描述 / 格式
    不进——它们不影响切片产物，把它们算进去会让每个库永远显示「待更新索引」。

    形状与 :func:`settings_of` 共用同一份口径（越界回落），因为比较的是「旧版参数 vs
    当前设置」，两边口径一旦不同，一次误报就会让人学会忽略这个提示。
    """

    values = settings_of(kb)
    return {
        "split_strategy": (kb.split_strategy if kb is not None else SPLIT_STRUCTURE)
        or SPLIT_STRUCTURE,
        "chunk_size": values["chunk_size"],
        "chunk_overlap": values["chunk_overlap"],
        "section_part_max_chars": values["section_part_max_chars"],
    }


def _default_chunk_overlap(chunk_size: int) -> int:
    """回落默认切块重叠：优先取全局 ``settings.CHUNK_OVERLAP``，非法或 >= chunk_size 时保底。"""

    from app.core.config import settings

    fallback = settings.CHUNK_OVERLAP
    if (
        isinstance(fallback, bool)
        or not isinstance(fallback, int)
        or not (MIN_CHUNK_OVERLAP <= fallback < chunk_size)
    ):
        fallback = DEFAULT_CHUNK_OVERLAP
    return fallback if MIN_CHUNK_OVERLAP <= fallback < chunk_size else 0


def settings_of(kb: KnowledgeBase | None) -> dict[str, int]:
    """从 settings 里取切块数值旋钮，缺失或越界时回落到默认值。

    越界值回落而不是抛错：正常路径上这些值由 Pydantic 挡住，能读到越界值只可能
    是手工改库或历史数据。带着默认值继续索引，好过让文档永远进不了库。

    ``chunk_overlap`` 下沉为知识库级配置（#281）：合法范围 ``[0, chunk_size)``，缺失或越界
    回落全局 ``settings.CHUNK_OVERLAP``（默认 50）。

    ``section_part_max_chars``（第 16 步 #207）是**节段**的字数上限：超过就在片边界
    把这一节切成若干段，段与段是不同的节。它是「一条结果不会上万字」的根。
    """

    raw = (kb.settings if kb is not None else None) or {}
    chunk_size = raw.get("chunk_size", DEFAULT_CHUNK_SIZE)
    if (
        isinstance(chunk_size, bool)
        or not isinstance(chunk_size, int)
        or not MIN_CHUNK_SIZE <= chunk_size <= MAX_CHUNK_SIZE
    ):
        chunk_size = DEFAULT_CHUNK_SIZE
    raw_overlap = raw.get("chunk_overlap")
    if (
        isinstance(raw_overlap, bool)
        or not isinstance(raw_overlap, int)
        or not (MIN_CHUNK_OVERLAP <= raw_overlap < chunk_size)
    ):
        chunk_overlap = _default_chunk_overlap(chunk_size)
    else:
        chunk_overlap = raw_overlap
    part_max = raw.get("section_part_max_chars", DEFAULT_SECTION_PART_MAX_CHARS)
    if (
        isinstance(part_max, bool)
        or not isinstance(part_max, int)
        or not MIN_SECTION_PART_MAX_CHARS <= part_max <= MAX_SECTION_PART_MAX_CHARS
    ):
        part_max = DEFAULT_SECTION_PART_MAX_CHARS
    return {
        "chunk_size": chunk_size,
        "chunk_overlap": chunk_overlap,
        "section_part_max_chars": part_max,
    }
