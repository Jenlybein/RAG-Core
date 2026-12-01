"""#267 (T4)：``key_policies`` 新增受控 Research 独立预算参数六列。

## 这条迁移改了什么

为 ``key_policies`` 新增六项独立可控的受控 Research 预算列（均受全局硬上下界约束）：

1. ``research_max_points``（``Integer``, ``NOT NULL``, ``server_default="5"``）：
   最多分解的要点个数（合法区间 ``1~6``）。
2. ``research_max_first_round_queries``（``Integer``, ``NOT NULL``, ``server_default="4"``）：
   首轮并行子检索条数上限（合法区间 ``1~5``）。
3. ``research_max_followup_rounds``（``Integer``, ``NOT NULL``, ``server_default="2"``）：
   最多补证轮数（合法区间 ``0~3``）。
4. ``research_max_followup_queries``（``Integer``, ``NOT NULL``, ``server_default="2"``）：
   每轮定向补证子检索条数上限（合法区间 ``1~4``）。
5. ``research_max_model_calls``（``Integer``, ``NOT NULL``, ``server_default="5"``）：
   整次调用的模型调用次数上限（合法区间 ``2~7``）。
6. ``research_stage_budget_seconds``（``Integer``, ``NOT NULL``, ``server_default="90"``）：
   阶段间时间预算（秒，合法区间 ``15~180``）。

## 为什么带 ``server_default`` 且 ``NOT NULL``

``KeyPolicySnapshot`` 对每一列都不做缺省兜底（缺值即 ``TypeError``）。带上服务端默认值后，
存量 ``key_policies`` 记录在升级后立即平滑生效，无需手工回填。

## downgrade 是完整的

六列均对称删除，可干净回滚至 ``c9e4f2a8b1d5``。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d1a6e9c4f3b7"
down_revision: str | None = "c9e4f2a8b1d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RESEARCH_COLUMNS: tuple[tuple[str, int], ...] = (
    ("research_max_points", 5),
    ("research_max_first_round_queries", 4),
    ("research_max_followup_rounds", 2),
    ("research_max_followup_queries", 2),
    ("research_max_model_calls", 5),
    ("research_stage_budget_seconds", 90),
)


def upgrade() -> None:
    for column_name, default_value in RESEARCH_COLUMNS:
        op.add_column(
            "key_policies",
            sa.Column(
                column_name,
                sa.Integer(),
                nullable=False,
                server_default=str(default_value),
            ),
        )


def downgrade() -> None:
    for column_name, _default_value in reversed(RESEARCH_COLUMNS):
        op.drop_column("key_policies", column_name)
