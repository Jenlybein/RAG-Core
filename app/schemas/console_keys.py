"""控制面 Key 与密钥配置（``/console/keys``、``/console/key-policies``）的请求 / 响应模型。

与数据面共用同一个响应壳，但**不复用它的入参**：数据面按 Key 鉴权、只收 ``kb_ids`` /
``query``，这一面的请求体是人手动填的「一把 Key + 一套配置」。

两处刻意的写法：

- **列表与签发看到的不是同一个形状**。列表里的 ``key_masked`` 是 ``rc_live_…4f3a2``，
  由库里的 ``key_tail`` 拼成；完整 Key 只在**签发那一次**的 ``IssuedKeyData.key_plaintext``
  里出现，此后任何人（包括平台管理员）都无法再取回——库里只有 scrypt 哈希。
- **签发请求里的 ``policy`` 是一整组**，不是「可选字段 + 服务端补默认值」的拼接：一套配置
  必须一次说清「范围 / 五个授权位 / 三本账额度 / 三项参数 / 形状」，否则签发那一刻的自洽
  校验就没有输入。可选字段在这里显式给默认值，服务层看到的永远是**完整**的一组值。

**第 13 步起配置里没有档位名**（ADR-0032）：``profile`` 与 ``custom_options`` 已从表里
删除，用多好由 ``retrieval_mode`` / ``retrieval_top_k`` / ``retrieval_rerank`` 三项直参数
表达。它们写成具名字段（而不是一个自由字典）：值非法时要答「参数结构错误」（20002）而不是
先落进库里等运行时才发现。
"""

from __future__ import annotations

from typing import Any

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.key_policy import KeyPolicy
from app.models.api_key import ApiKey
from app.services.research_limits import (
    RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT,
    RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT,
    RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT,
    RESEARCH_MAX_MODEL_CALLS_DEFAULT,
    RESEARCH_MAX_POINTS_DEFAULT,
    RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT,
)
from app.services.retrieval_options import (
    DECOMPOSE_MAX_SUB_QUERIES_DEFAULT,
    DECOMPOSE_PER_SUB_TOP_K_DEFAULT,
)
from app.utils.id_generator import mask_api_key_tail


class KeyPolicyData(BaseModel):
    """一套密钥配置的**全量**值（列表、签发、改配置的响应都用这一个形状）。"""

    policy_id: str
    name: str
    # ── 第一组：数据范围 ──
    allowed_kb_ids: list[str]
    # ── 第二组：五个授权位 ──
    retrieve_allowed: bool
    rewrite_allowed: bool
    decompose_allowed: bool
    research_allowed: bool
    rerank_allowed: bool
    # ── 第三组：三本账额度（Key 级那一半）──
    retrieve_qps: int
    retrieve_daily: int
    rerank_qps: int
    rerank_daily: int
    llm_qps: int
    llm_daily: int
    # ── 第四组：三项直参数 + 查询分解独立参数（#244）+ 受控 Research 预算参数（#267）──
    retrieval_mode: str
    retrieval_top_k: int
    retrieval_rerank: bool
    decompose_max_sub_queries: int
    decompose_per_sub_top_k: int
    research_max_points: int
    research_max_first_round_queries: int
    research_max_followup_rounds: int
    research_max_followup_queries: int
    research_max_model_calls: int
    research_stage_budget_seconds: int
    # ── 第五组：结果形状 ──
    include_parent: bool
    expand_table_rows: bool
    #: 一条结果正文的硬上限（字符，第 16 步 #207）。
    max_unit_chars: int


class KeyData(BaseModel):
    """列表里的一行。

    ``policy`` 允许为空是**结构上的事实**：配置独立于 Key（删 Key 不删配置），反过来一条
    指向已不存在的配置的 Key 也可能被人手修库造出来。此时如实回 ``null``，而不是编一套
    默认值——那会让「这把 Key 能查什么」看起来还有答案。

    **这里没有 ``key_value``**：原文在签发之后就取不回来了，留一个恒为空的字段只会让人
    以为「有时候会填」。需要原文的调用点看 :class:`IssuedKeyData`。
    """

    key_id: str
    label: str | None
    key_masked: str
    status: str
    policy: KeyPolicyData | None
    #: 过渡密钥（重新生成后 24 小时内仍可用的旧密钥本体）的打码形态；没轮换过就是 ``None``。
    prev_key_masked: str | None = None
    #: 过渡窗口的截止时刻（带时区的 ISO 串）；``None`` = 没有过渡密钥。
    prev_key_expires_at: str | None = None
    #: 最近一次重新生成的时刻；``None`` = 从没轮换过。
    rotated_at: str | None = None


class IssuedKeyData(KeyData):
    """签发成功后的那一行：比列表多一个**只此一次**的 ``key_plaintext``。

    单独成一个模型而不是给 :class:`KeyData` 加个可选字段：列表与签发是两条路径，字段在
    哪一个响应里出现，应当由类型说清楚，而不是由「这次是不是 null」说清楚。
    """

    key_plaintext: str


class KeyListData(BaseModel):
    keys: list[KeyData]


class KeySummaryItem(BaseModel):
    """策略分组卡片里的一把 Key 摘要（不重复嵌套整份 ``policy``）。"""

    key_id: str
    label: str | None
    key_masked: str
    status: str
    created_at: str | None = None
    prev_key_masked: str | None = None
    prev_key_expires_at: str | None = None
    rotated_at: str | None = None


class KeyPolicyGroupData(BaseModel):
    """一套策略及其旗下绑定的全部 Key（含 0 Key 空闲策略）。"""

    policy: KeyPolicyData
    key_count: int
    keys: list[KeySummaryItem]


class KeyPolicyListData(BaseModel):
    policies: list[KeyPolicyGroupData]


class RevokePreviousData(BaseModel):
    """作废过渡密钥的回执。

    ``revoked=False`` 是**幂等**的答案（没有过渡密钥可作废），不是错误：界面上的按钮只在
    窗口期内出现，但重试、双击、两个标签页同时点都不该变成一个错误码。
    """

    key_id: str
    revoked: bool


class KeyPolicyInput(BaseModel):
    """签发时随 Key 一起建的那套配置（全量）。

    默认值与 ``key_policies`` 列默认值**同源同义**：只开基线 ``retrieve`` 一个位、加工能力
    的两本账全 0、形状全开、白名单为空（空 = 什么都没圈定，不是「全部」）。QPS 与日配额
    没有默认值：它们必须由人填，「忘了填」不该被一个看起来合理的兜底值掩盖。
    """

    model_config = ConfigDict(extra="forbid")

    allowed_kb_ids: list[str] = Field(default_factory=list)
    retrieve_allowed: bool = True
    rewrite_allowed: bool = False
    decompose_allowed: bool = False
    research_allowed: bool = False
    rerank_allowed: bool = False
    retrieve_qps: int
    retrieve_daily: int
    #: 加工能力的两本账**有默认值 0**，与列默认值同义：新 Key 不该自带一次改写或一次
    #: 约 30 秒的 Research。这也是它们与 ``retrieve_qps`` / ``retrieve_daily``（必须由人
    #: 填）的不同之处——「忘了填」在这里等于「不要」，而不是「额度未知」。
    rerank_qps: int = 0
    rerank_daily: int = 0
    llm_qps: int = 0
    llm_daily: int = 0
    retrieval_mode: str = "vector"
    retrieval_top_k: int = 5
    retrieval_rerank: bool = False
    #: 查询分解独立参数（#244）：不让 Pydantic 提前做强转或 20002 拒绝，统一交由服务层按
    #: 严格整型与区间校验并返回 20015。
    decompose_max_sub_queries: Any = DECOMPOSE_MAX_SUB_QUERIES_DEFAULT
    decompose_per_sub_top_k: Any = DECOMPOSE_PER_SUB_TOP_K_DEFAULT
    #: 受控 Research 独立预算参数（#267）：同样交由服务层严格校验并返回 20015。
    research_max_points: Any = RESEARCH_MAX_POINTS_DEFAULT
    research_max_first_round_queries: Any = RESEARCH_MAX_FIRST_ROUND_QUERIES_DEFAULT
    research_max_followup_rounds: Any = RESEARCH_MAX_FOLLOWUP_ROUNDS_DEFAULT
    research_max_followup_queries: Any = RESEARCH_MAX_FOLLOWUP_QUERIES_DEFAULT
    research_max_model_calls: Any = RESEARCH_MAX_MODEL_CALLS_DEFAULT
    research_stage_budget_seconds: Any = RESEARCH_STAGE_BUDGET_SECONDS_DEFAULT
    include_parent: bool = True
    expand_table_rows: bool = True
    max_unit_chars: int = 2000

    def provided(self) -> dict[str, Any]:
        """交给服务层的完整一组值；未知字段已在 schema 上被 ``extra=forbid`` 拦下。"""

        return self.model_dump()


class KeyIssueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: 给人看的备注名（面板与日志用它分清「这是哪套集成」），鉴权永远不读它。
    label: str | None = Field(default=None, max_length=128)
    #: 复用已有策略时传入策略 ID（与 ``policy`` 互斥二选一）。
    policy_id: str | None = Field(default=None, min_length=1)
    #: 新建策略并签发时传入完整配置（与 ``policy_id`` 互斥二选一）。
    policy: KeyPolicyInput | None = None

    @model_validator(mode="after")
    def _validate_policy_choice(self) -> KeyIssueRequest:
        has_policy_id = self.policy_id is not None
        has_policy = self.policy is not None
        if has_policy_id == has_policy:
            raise ValueError("policy_id 与 policy 必须且只能二选一提供")
        return self


class KeyDeleteData(BaseModel):
    key_id: str
    deleted: bool


class DeleteKeyPolicyData(BaseModel):
    policy_id: str
    deleted: bool = True


class KeyPolicyPatchRequest(BaseModel):
    """改一套配置：**部分字段更新**，没发的（以及发 ``null`` 的）都表示「这次不动它」。

    三项参数各自独立可改：面板上一次只动一个输入框，不该被迫把另外两项一起重发
    （重发就要处理「读到旧值再写回」的竞态）。
    """

    model_config = ConfigDict(extra="forbid")

    allowed_kb_ids: list[str] | None = None
    retrieve_allowed: bool | None = None
    rewrite_allowed: bool | None = None
    decompose_allowed: bool | None = None
    research_allowed: bool | None = None
    rerank_allowed: bool | None = None
    retrieve_qps: int | None = None
    retrieve_daily: int | None = None
    rerank_qps: int | None = None
    rerank_daily: int | None = None
    llm_qps: int | None = None
    llm_daily: int | None = None
    retrieval_mode: str | None = None
    retrieval_top_k: int | None = None
    retrieval_rerank: bool | None = None
    decompose_max_sub_queries: Any = None
    decompose_per_sub_top_k: Any = None
    research_max_points: Any = None
    research_max_first_round_queries: Any = None
    research_max_followup_rounds: Any = None
    research_max_followup_queries: Any = None
    research_max_model_calls: Any = None
    research_stage_budget_seconds: Any = None
    include_parent: bool | None = None
    expand_table_rows: bool | None = None
    max_unit_chars: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=128)

    def provided(self) -> dict[str, Any]:
        """这次真的要改的字段：没发的、以及发了 ``null`` 的都不算。"""

        return self.model_dump(exclude_unset=True, exclude_none=True)


class KeyPolicyPatchData(BaseModel):
    policy_id: str
    before: dict[str, Any]
    after: dict[str, Any]
    #: 这次**真的**变了的字段，按列名排序；空列表表示给出的字段都与原值相同。
    changed: list[str]
    #: 当前绑定到该策略的 API Key 数量（改完下一次调用即对这些 Key 全部生效）。
    affected_key_count: int = 0


# ─────────────────────────────────────────────────────────── 行 → 响应体


def key_masked_of(key_tail: str) -> str:
    """``rc_live_…4f3a2``：前缀（常量）+ 省略号 + 末 5 位（规则收在 :mod:`app.utils.id_generator`）。

    入参是库里那一列 ``key_tail``，不是原文——签发之后原文不存在，mask 只能这样拼。
    """

    return mask_api_key_tail(key_tail)


def policy_data_of(policy: KeyPolicy) -> KeyPolicyData:
    return KeyPolicyData(
        policy_id=policy.id,
        name=policy.name,
        allowed_kb_ids=list(policy.allowed_kb_ids),
        retrieve_allowed=policy.retrieve_allowed,
        rewrite_allowed=policy.rewrite_allowed,
        decompose_allowed=policy.decompose_allowed,
        research_allowed=policy.research_allowed,
        rerank_allowed=policy.rerank_allowed,
        retrieve_qps=policy.retrieve_qps,
        retrieve_daily=policy.retrieve_daily,
        rerank_qps=policy.rerank_qps,
        rerank_daily=policy.rerank_daily,
        llm_qps=policy.llm_qps,
        llm_daily=policy.llm_daily,
        retrieval_mode=policy.retrieval_mode,
        retrieval_top_k=policy.retrieval_top_k,
        retrieval_rerank=policy.retrieval_rerank,
        decompose_max_sub_queries=policy.decompose_max_sub_queries,
        decompose_per_sub_top_k=policy.decompose_per_sub_top_k,
        research_max_points=policy.research_max_points,
        research_max_first_round_queries=policy.research_max_first_round_queries,
        research_max_followup_rounds=policy.research_max_followup_rounds,
        research_max_followup_queries=policy.research_max_followup_queries,
        research_max_model_calls=policy.research_max_model_calls,
        research_stage_budget_seconds=policy.research_stage_budget_seconds,
        include_parent=policy.include_parent,
        expand_table_rows=policy.expand_table_rows,
        max_unit_chars=policy.max_unit_chars,
    )


def _isoformat(value: datetime | None) -> str | None:
    """datetime → 带时区的 ISO 串（``None`` 原样传）。

    与 `console_kb_service._isoformat` 同一条纪律：naive 一律按 UTC 贴标签，否则
    `new Date()` 在 +08 的浏览器里会把「过渡窗口到几点」算错 8 小时——而那一格正是
    用户判断「旧 Key 还能用多久」的唯一依据。
    """

    if value is None:
        return None
    # DB 里存的是 naive 的 UTC（与应用同一份 `now()`），一律按 UTC 贴标签。
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()


def key_data_of(api_key: ApiKey, policy: KeyPolicy | None) -> KeyData:
    return KeyData(
        key_id=api_key.id,
        label=api_key.label,
        key_masked=key_masked_of(api_key.key_tail),
        status=api_key.status,
        policy=policy_data_of(policy) if policy is not None else None,
        prev_key_masked=(
            key_masked_of(api_key.prev_key_tail) if api_key.prev_key_tail is not None else None
        ),
        prev_key_expires_at=_isoformat(api_key.prev_key_expires_at),
        rotated_at=_isoformat(api_key.rotated_at),
    )


def issued_key_data_of(api_key: ApiKey, policy: KeyPolicy | None, plaintext: str) -> IssuedKeyData:
    """签发响应：列表那一行 + 原文。``plaintext`` 由服务层的 :class:`MintedKey` 给。"""

    row = key_data_of(api_key, policy)
    return IssuedKeyData(**row.model_dump(), key_plaintext=plaintext)


def key_summary_item_of(api_key: ApiKey) -> KeySummaryItem:
    return KeySummaryItem(
        key_id=api_key.id,
        label=api_key.label,
        key_masked=key_masked_of(api_key.key_tail),
        status=api_key.status,
        created_at=_isoformat(api_key.created_at),
        prev_key_masked=(
            key_masked_of(api_key.prev_key_tail) if api_key.prev_key_tail is not None else None
        ),
        prev_key_expires_at=_isoformat(api_key.prev_key_expires_at),
        rotated_at=_isoformat(api_key.rotated_at),
    )


def policy_group_data_of(policy: KeyPolicy, keys: list[ApiKey]) -> KeyPolicyGroupData:
    return KeyPolicyGroupData(
        policy=policy_data_of(policy),
        key_count=len(keys),
        keys=[key_summary_item_of(item) for item in keys],
    )
