"""#244：``key_policies`` 新增独立查询分解参数两列。

## 这条迁移改了什么

为 ``key_policies`` 新增两项独立于 ``retrieval_top_k`` 的查询分解配置列：

1. ``decompose_max_sub_queries``（``Integer``, ``NOT NULL``, ``server_default="4"``）：
   最多分解的子问题数（合法区间 ``2~6``）。
2. ``decompose_per_sub_top_k``（``Integer``, ``NOT NULL``, ``server_default="3"``）：
   每个子问题最多返回的块数（合法区间 ``1~5``，运行时受套餐 ``max_top_k`` 封顶裁剪）。

## 为什么带 ``server_default`` 且 ``NOT NULL``

``KeyPolicySnapshot`` 对每一列都不做缺省兜底（缺值即 ``TypeError``）。带上服务端默认值
``4`` / ``3`` 后，既有 ``key_policies`` 记录在升级后立即平滑生效，无需手工回填。

## downgrade 是完整的

两列均对称删除，可干净回滚至 ``a7c3d9e1f4b2``。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9e4f2a8b1d5"
down_revision: str | None = "a7c3d9e1f4b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DECOMPOSE_MAX_SUB_QUERIES_DEFAULT = 4
DECOMPOSE_PER_SUB_TOP_K_DEFAULT = 3


def upgrade() -> None:
    op.add_column(
        "key_policies",
        sa.Column(
            "decompose_max_sub_queries",
            sa.Integer(),
            nullable=False,
            server_default=str(DECOMPOSE_MAX_SUB_QUERIES_DEFAULT),
        ),
    )
    op.add_column(
        "key_policies",
        sa.Column(
            "decompose_per_sub_top_k",
            sa.Integer(),
            nullable=False,
            server_default=str(DECOMPOSE_PER_SUB_TOP_K_DEFAULT),
        ),
    )


def downgrade() -> None:
    op.drop_column("key_policies", "decompose_per_sub_top_k")
    op.drop_column("key_policies", "decompose_max_sub_queries")
