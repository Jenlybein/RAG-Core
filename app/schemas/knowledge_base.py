"""建库 / 列库接口的请求 / 响应模型。

``tenant_id`` 由服务端从占位 Key 解出，不进请求体。
"""

from datetime import datetime


from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.knowledge_base import (
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_SECTION_PART_MAX_CHARS,
    MAX_CHUNK_SIZE,
    MAX_SECTION_PART_MAX_CHARS,
    MIN_CHUNK_OVERLAP,
    MIN_CHUNK_SIZE,
    MIN_SECTION_PART_MAX_CHARS,
    FormatKind,
    SplitStrategy,
)


class CreateKBRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    # **必填、无默认**：切块策略决定索引期按标题结构还是固定窗口切分，给默认值等于让调用方在
    # 不知情的情况下被套上一种切块方式。
    split_strategy: SplitStrategy
    # 不传就按策略默认补全（#234 起 structure 与 size 均默认五种格式全开，均可按需收窄）。
    allowed_formats: list[FormatKind] | None = None
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE)
    #: 切块重叠长度（token，#281）：必须满足 ``0 <= chunk_overlap < chunk_size``，缺省回退全局默认 50。
    chunk_overlap: int = Field(
        default=DEFAULT_CHUNK_OVERLAP, ge=MIN_CHUNK_OVERLAP, lt=MAX_CHUNK_SIZE
    )
    #: 节段上限（第 16 步 #207）：超过就在片边界把一节切成几段。改它必须重建索引。
    section_part_max_chars: int = Field(
        default=DEFAULT_SECTION_PART_MAX_CHARS,
        ge=MIN_SECTION_PART_MAX_CHARS,
        le=MAX_SECTION_PART_MAX_CHARS,
    )

    @model_validator(mode="after")
    def _validate_chunk_overlap(self) -> "CreateKBRequest":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError(
                f"chunk_overlap 必须小于 chunk_size（当前 chunk_overlap={self.chunk_overlap}，chunk_size={self.chunk_size}）"
            )
        return self


class CreateKBData(BaseModel):
    kb_id: str
    name: str
    tenant_id: str
    split_strategy: str
    allowed_formats: list[str]
    chunk_size: int
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP
    section_part_max_chars: int
    created_at: datetime


class KnowledgeBaseItem(BaseModel):
    kb_id: str
    name: str
    tenant_id: str
    split_strategy: str
    allowed_formats: list[str]
    chunk_size: int


class KnowledgeBaseListData(BaseModel):
    """这把 Key 可见的库：本租户的库再按密钥配置的数据范围收窄（越界的库不出现）。"""

    knowledge_bases: list[KnowledgeBaseItem]
