"""控制面「知识库与文档」接口的请求 / 响应模型。

树接口的形状由前端 ``KnowledgeBaseNode`` 决定：**一次拿全**，空库的 ``documents`` 是
``[]`` 而不是 ``null``（列表页用它区分父子行）。文档项直接复用数据面的
:class:`app.schemas.document.DocumentListItem`：两边的字段集本来就是同一个
「进度摘要」，各写一份迟早会漂移。

建库与上传/重建/删除的回执也复用数据面的 ``CreateKBData`` / ``UploadDocumentData`` /
``ReindexDocumentData`` / ``DeleteDocumentData``：控制面换的是门（会话 cookie 而不是
API Key），**不是契约**；前端从阶段 1 切到阶段 2 时不该看到响应形状变化。

``extra="forbid"`` 照仓库习惯：``tenant_id``、``kb_id`` 这类由路径或会话决定的字段
不许出现在请求体里，多发一个键就是参数错误（20002）。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.models.knowledge_base import (
    DEFAULT_CHUNK_OVERLAP,
    MAX_CHUNK_SIZE,
    MAX_SECTION_PART_MAX_CHARS,
    MIN_CHUNK_OVERLAP,
    MIN_CHUNK_SIZE,
    MIN_SECTION_PART_MAX_CHARS,
    FormatKind,
    SplitStrategy,
)
from app.schemas.document import DocumentListItem


class ConsoleUploadDocumentRequest(BaseModel):
    """控制面 JSON 上传：``kb_id`` 在路径里，正文只收 ``title`` 与 ``content``。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1)


class DocumentStatusCountsData(BaseModel):
    """四态各有多少篇。字段名写死而不是 ``dict[int, int]``：JSON 的键只能是字符串，
    一个 ``{"1": 10}`` 会在前端变成「看不见的字符串键」，而这里每个字段名都是一句人话。
    """

    success: int = 0
    failed: int = 0
    processing: int = 0
    queued: int = 0

    model_config = ConfigDict(extra="forbid")


class KnowledgeBaseSummaryData(BaseModel):
    """**库级摘要**：卡片网格与详情页 header 用的那一份，**不含文档数组**。

    为什么把它从 :class:`KnowledgeBaseNode` 里拆出来：树接口一次把整个租户的所有文档
    咽下去（一个 5000 篇的库就是 5000 行 × 每个库），而卡片上只显示四个数字。拆开之后
    「看库」与「看库里的文档」是两个请求、两种刷新节奏——这正是「进详情总要刷新一次」
    的根：详情以前没有自己的请求，只能读列表那一份。
    """

    kb_id: str
    name: str
    description: str | None = None
    split_strategy: str
    allowed_formats: list[str]
    chunk_size: int
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP
    #: 节段阈值。**必填**：给默认 2000 会让「漏传」与「真的是 2000」长得一样，
    #: 而界面把它当事实显示（「节段上限 2000」）——那是在替库编一个设置。
    section_part_max_chars: int
    #: 文档总数（**不随分页变**）。
    document_count: int
    #: 四态各有多少篇：卡片上「3 篇失败」与顶部「有文档在跑」都读它。
    status_counts: DocumentStatusCountsData = DocumentStatusCountsData()
    #: 这个库在**当前代 × 当前稿**下的切片总数（与检索口径一致）。
    chunk_count: int
    #: 「N 篇待更新」（现场九·第三步）：按篇比设置指纹得出的篇数。0 = 全部是最新的。
    stale_documents: int = 0
    token_usage: TokenUsageData | None = None

    model_config = ConfigDict(extra="forbid")


class KbDocumentRowData(BaseModel):
    """详情表的一行：文档自身状态 + 文档版本 / 待生效版本 / 索引版本 / 切片数。"""

    document_id: str
    title: str
    source_type: str
    #: 四态：1 成功 / 2 失败 / 3 索引中 / 4 排队中。
    status: int
    #: 当前在线索引版本 × 当前在线文档版本的切片数。
    chunk_count: int = 0
    token_count: int = 0
    error_message: str | None = None
    #: 当前在线文档版本号（回滚后可回退）。
    current_version: int
    #: 待生效文档版本号（排队/索引中或最近一次构建失败的目标版本；无在途更新时为 None）。
    pending_version: int | None = None
    #: 当前在线索引版本号（NULL 表示尚未生成任何索引版本）。
    current_index_generation: int | None = None
    #: 是否落后于知识库当前切块设置（与 ``kb.stale_documents`` 判据 1:1 同源）。
    is_stale: bool = False
    #: 当前保留的历史文档版本总数。
    version_count: int = 0
    created_at: str | None = None

    model_config = ConfigDict(extra="forbid")


class KnowledgeBaseListData(BaseModel):
    """库列表（卡片网格）：只有摘要，没有文档数组。"""

    items: list[KnowledgeBaseSummaryData]
    #: 服务端给这份数据打的时间戳（ISO 串）。前端拿它显示「数据更新于 14:03:12」——
    #: 没有这一格，「自动刷新停了」与「数据卡住了」在界面上长得一模一样。
    generated_at: str


class KbDocumentsData(BaseModel):
    """详情页一次拿全：库摘要 + 一页文档。"""

    kb: KnowledgeBaseSummaryData
    documents: list[KbDocumentRowData]
    total: int
    page: int
    page_size: int
    generated_at: str


class TokenUsageData(BaseModel):
    """一个库的 token 容量占用（#221 / 用户故事 #13）。

    ``limit`` 来自套餐（``max_tokens_per_kb``），``used`` 是库里所有文档 ``token_count``
    的合计。**空库也报**（used=0）而不是 ``None``：界面上「0 / 3 万」是一句有用的话，
    「未统计」在这里没有意义——这个数是我们自己算的。
    """

    used: int
    limit: int


class KnowledgeBaseNode(BaseModel):
    """一条库 + 它名下的全部文档（控制面按会话租户取全量，不做白名单收窄）。"""

    kb_id: str
    name: str
    description: str | None = None
    split_strategy: str
    allowed_formats: list[str]
    chunk_size: int
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP
    #: 节段阈值（第 16 步 #207）：库的切块设置之一，读侧要回显才能「改了再改」。
    section_part_max_chars: int = 2000
    #: 「N 篇待更新」：按篇比设置指纹得出的篇数。0 = 全部最新。
    stale_documents: int = 0
    #: 这个库的 token 容量占用；``None`` 只出现在「拿不到套餐」的降级路径上。
    token_usage: TokenUsageData | None = None
    documents: list[DocumentListItem]


class UpdateKBSettingsRequest(BaseModel):
    """改知识库的基础信息或切块设置（第 16 步 #207，#281 拆分基础信息与切块参数）。

    **不传 = 不改**（``None`` / 未传语义）。

    - 基础信息（``name`` / ``description`` / ``allowed_formats``）：修改后立即生效，
      不需要 ``confirm=true``，也不触发重建；
    - 切块参数（``split_strategy`` / ``chunk_size`` / ``chunk_overlap`` /
      ``section_part_max_chars``）：任一项发生变更时必须显式 ``confirm=true``
      （否则回 ``20015`` / ``PARAM_ERROR``），并在保存后按篇投递待更新文档重建。
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    allowed_formats: list[FormatKind] | None = None
    split_strategy: SplitStrategy | None = None
    chunk_size: int | None = Field(default=None, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE)
    chunk_overlap: int | None = Field(default=None, ge=MIN_CHUNK_OVERLAP, lt=MAX_CHUNK_SIZE)
    section_part_max_chars: int | None = Field(
        default=None, ge=MIN_SECTION_PART_MAX_CHARS, le=MAX_SECTION_PART_MAX_CHARS
    )
    confirm: bool = False


class UpdateKBSettingsData(BaseModel):
    """改设置的回执：新设置 + 这次投递了多少篇重建。"""

    kb_id: str
    name: str
    description: str | None = None
    split_strategy: str
    allowed_formats: list[str]
    chunk_size: int
    chunk_overlap: int
    section_part_max_chars: int
    #: 本次真的投进队列的篇数（``prepare_for_indexing`` 抢不到的篇不计）。
    documents_dispatched: int
    #: 索引版本待更新的篇数（仅修改基础信息时为 0）；大于 ``documents_dispatched`` 只表示
    #: 这次未投完（撞上限或 CAS 抢不到），再点一次「重建」会接着投剩下的待更新文档。
    documents_total: int


class RebuildKBData(BaseModel):
    """重建一个库的回执：**按篇投递**的结果（设置没变，所以不回吐设置）。

    进度不再由服务端记账：前端看每篇自己的 ``status``。回执里两个数回答「这一批投了多少、
    还有多少篇索引版本待更新」：`documents_total` 是索引版本待更新的篇数，不是全库文档数；
    `dispatched < total` 只表示这次没投完（撞上限或 CAS 抢不到），可再次点击继续投递。
    """

    kb_id: str
    documents_dispatched: int
    documents_total: int


class KBSettingsPreviewData(BaseModel):
    """改设置前的确认弹窗：当前设置 + 这次重建的量。"""

    kb_id: str
    name: str
    description: str | None = None
    split_strategy: str
    allowed_formats: list[str]
    chunk_size: int
    chunk_overlap: int
    section_part_max_chars: int
    documents_to_rebuild: int
    chunks_to_rebuild: int


class KnowledgeBaseTreeData(BaseModel):
    knowledge_bases: list[KnowledgeBaseNode]


class DeleteKnowledgeBaseData(BaseModel):
    """删库回执：本票只删空库，删成功时库行与它（必然为空）的文档都不在了。"""

    kb_id: str
    deleted: bool


class DocumentContentData(BaseModel):
    """一份文档的原文（控制面只读）。

    只读接口，所以形状照着「看清这份文档本身」来给，而不是照某个写回执：

    - ``content`` 是**被切块的那份文本**（JSON 模式读库里的 content，文件模式现场解析
      落盘文件），与 Worker 用同一个函数产出，因此和检索命中的切片同源。
    - ``truncated`` / ``length`` 是一对：前者只说「给全了没有」，后者是**原文真实长度**。
      只给截断后的内容而不说长度，会让用户以为文档只有这么长。
    - ``status`` 带上是因为「原文能看」与「索引成功」是两件事：失败文档照样有原文，
      而用户正是要靠这份原文判断解析有没有出错。
    """

    document_id: str
    title: str
    source_type: str
    source_filename: str | None
    status: int
    content: str
    truncated: bool
    length: int
