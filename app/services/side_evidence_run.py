"""旁证跑批的接线层：裁判与召回**从哪来**（#109）。

单独一层是为了让 :mod:`app.services.side_evidence` 保持纯净（纯函数 + 可注入依赖，
离线可测），而「真库里裁判用哪套模型、召回走哪条链路」这类环境问题集中在一处：

* **裁判用库里的模型配置**（``model_configs``），与运行时装配同一套；库不可达才回落
  ``.env``。本仓库里两个来源都可能存在，官方口径是「运行时优先读库」（#107 报告里记过
  这一条：只读 ``.env`` 会让人把「库配置可用」误判成「账户欠费」）。
* **召回走向量 + 关键词 + 融合的真实链路**（``rag_service.retrieve``，与 ``eval_runner``
  同一套）。旁证要回答的是「我们真正返回的片段能不能覆盖标准答案」，所以**不能**拿标注
  切片当召回结果——那样两指标必然接近 1.0，等于自己跟自己比。

裁判失败（欠费 / 限流 / 超时）会在这里表现为每题一条 ``error``，最终由
:func:`app.services.side_evidence.run_side_evidence` 汇总成 ``status=failed``，
而不是悄悄产出一份「CP/CR 都是 0」的报告。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import structlog

from app.services.result_collapse import MAX_UNIT_CHARS_DEFAULT
from app.services.side_evidence import run_side_evidence

logger = structlog.get_logger(__name__)


#: 离线固定参考生成器提示词（仅用于 RAGAS 语义评测，绝不侵入生产 /rag/* 只返切片边界）。
_REFERENCE_GEN_SYSTEM = (
    "你是离线评测专用的固定参考回答生成器。请严格且仅依据提供的检索上下文回答问题，"
    "不要编造上下文未提及的事实；若上下文不足以完整回答，请如实说明缺失点。"
)


class RagasJudge:
    """把 ragas 四维指标 + 离线固定参考生成器封装成统一 ``Judge``；``NaN`` 一律回 ``None``。"""

    def __init__(
        self,
        *,
        model: str,
        precision: Any,
        recall: Any,
        faithfulness: Any = None,
        answer_relevancy: Any = None,
        client: Any = None,
    ) -> None:
        self._model = model
        self._precision = precision
        self._recall = recall
        self._faithfulness = faithfulness
        self._answer_relevancy = answer_relevancy
        self._client = client

    @property
    def model(self) -> str:
        return self._model

    async def _score(self, metric: Any, **kwargs: Any) -> float | None:
        if metric is None:
            return None
        result = await metric.ascore(**kwargs)
        value = getattr(result, "value", None)
        if value is None or value != value:  # NaN 自己不等于自己
            return None
        return float(value)

    async def generate_reference_answer(
        self, question: str, contexts: Sequence[str]
    ) -> str:
        """离线专用固定参考回答生成（仅评测轨调用）。"""

        if self._client is None or not contexts:
            return ""
        joined = "\n\n".join(f"[{i + 1}] {ctx}" for i, ctx in enumerate(contexts))
        completion = await self._client.chat.completions.create(
            model=self._model,
            temperature=0.0,
            messages=[
                {"role": "system", "content": _REFERENCE_GEN_SYSTEM},
                {"role": "user", "content": f"问题：{question}\n\n检索上下文：\n{joined}"},
            ],
        )
        choices = getattr(completion, "choices", None) or []
        if not choices:
            return ""
        return str(getattr(choices[0].message, "content", "") or "").strip()

    async def context_precision(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None:
        return await self._score(
            self._precision,
            user_input=question,
            retrieved_contexts=list(contexts),
            reference=reference,
        )

    async def context_recall(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None:
        return await self._score(
            self._recall,
            user_input=question,
            retrieved_contexts=list(contexts),
            reference=reference,
        )

    async def faithfulness(
        self, *, question: str, contexts: Sequence[str], response: str
    ) -> float | None:
        return await self._score(
            self._faithfulness,
            user_input=question,
            retrieved_contexts=list(contexts),
            response=response,
        )

    async def answer_relevancy(self, *, question: str, response: str) -> float | None:
        return await self._score(
            self._answer_relevancy,
            user_input=question,
            response=response,
        )


#: 库里没有模型配置、``.env`` 也没填 ``LLM_BASE_URL`` 时的兜底地址。
ARK_DEFAULT_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"


async def build_judge() -> RagasJudge:
    """按三层模型治理（``scene:ragas_eval`` → 角色 → 模型凭证）装配 RAGAS 裁判，``.env`` 兜底。"""

    from openai import AsyncOpenAI
    from ragas.llms import llm_factory
    from ragas.metrics.collections import ContextPrecisionWithReference, ContextRecall

    from app.core.config import settings
    from app.core.model_roles import SCENE_LOOKUP_PREFIX
    from app.db.async_session import AsyncSessionLocal
    from app.services import model_config_service

    base_url = api_key = model = None
    try:
        async with AsyncSessionLocal() as db:
            spec = await model_config_service.resolve_role_config(
                f"{SCENE_LOOKUP_PREFIX}ragas_eval", db=db
            )
        if spec is not None:
            base_url, model, api_key = spec.base_url, spec.model, spec.api_key
    except Exception as exc:  # noqa: BLE001 - 读配置失败不该让旁证整轮跑不了
        logger.warning("side_evidence_model_config_unreadable", error=type(exc).__name__)

    if not (base_url and model and api_key):
        base_url = settings.LLM_BASE_URL or ARK_DEFAULT_BASE_URL
        model = settings.LLM_MODEL
        api_key = getattr(settings, "ARK_API_KEY", "")
        logger.warning("side_evidence_judge_falls_back_to_env", model=model, has_key=bool(api_key))

    client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=120)
    llm = llm_factory(model, client=client)
    faith_metric = None
    rel_metric = None
    try:
        from ragas.metrics.collections import Faithfulness

        faith_metric = Faithfulness(llm=llm)
    except Exception:  # noqa: BLE001
        faith_metric = None
    try:
        from ragas.metrics.collections import AnswerRelevancy

        rel_metric = AnswerRelevancy(llm=llm)
    except Exception:  # noqa: BLE001
        rel_metric = None
    return RagasJudge(
        model=model,
        precision=ContextPrecisionWithReference(llm=llm),
        recall=ContextRecall(llm=llm),
        faithfulness=faith_metric,
        answer_relevancy=rel_metric,
        client=client,
    )


def build_retriever():
    """进程内真实链路：给定问题，回「这次真正返回的片段正文」。"""

    from app.core.config import settings
    from app.db.async_session import AsyncSessionLocal
    from app.services.eval_manifest import load_manifest
    from app.services.rag_service import retrieve
    from app.services.retrieval_options import RetrievalOptions

    # 只取 manifest 里**有语料**的那几个库：清单还会带上留给「空结果」用例的空库
    # ``kb-eval-empty``，那个库不在就不再建，检索会以「knowledge base not found」整单拒绝。
    #
    # 清单从 ``app.services.eval_manifest`` 读，**不是** ``scripts.eval_retrieval``：这条路径由
    # Worker 执行，应用不该依赖评测脚本的私有函数（``scripts/`` 也没有 ``__init__.py``，
    # 能不能 import 取决于 cwd）。
    layouts, _empty_kb_id = load_manifest()
    kb_ids = [layout.kb_id for layout in layouts]

    async def _run(question: str) -> list[str]:
        # 检索链路在异步栈上：旁证由 Hatchet 原生异步 Worker 执行，连接池跨任务复用。
        async with AsyncSessionLocal() as db:
            response = await retrieve(
                db,
                tenant_id=settings.DEV_TENANT_ID,
                # 旁证是**内部评测**跑的一次召回，不是租户的一次调用：不落用量账
                # （第 14 步 #200）。否则开发者租户的用量会被评测跑分填满。
                write_trace=False,
                kb_ids=kb_ids,
                query=question,
                options=RetrievalOptions(
                    mode="hybrid",
                    top_k=settings.TOP_K,
                    fold_to_sections=True,
                    expand_table_rows=True,
                    # 评测跑分不写账，但正文上限要跟生产一致：否则「评测里好好的、
                    # 线上被裁」这种差异会跑到指标里，而它其实与检索质量无关。
                    max_unit_chars=MAX_UNIT_CHARS_DEFAULT,
                    rerank=settings.RERANK_ENABLED,
                ),
                # 第 13 步：加工方式由端点表达。部署开着改写器就跑改写链，否则原句直查。
                query_variant="rewrite" if settings.QUERY_REWRITE_ENABLED else "direct",
            )
        return [str(chunk.get("content") or "") for chunk in response["retrieved_chunks"]]

    return _run


async def run_once(
    *,
    cases: Sequence[dict[str, Any]],
    out_dir: Path,
    run_id: str,
    limit: int | None = None,
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """一次完整跑批：装配裁判与召回 → 跑 → 落盘。控制台触发与命令行共用这一条。

    ``tenant_id`` 只在控制台触发时传：它决定状态文件里记多少归属信息，不参与「怎么跑」。

    **它是异步的**，因为整轮要共用一个事件循环（见 ``RagasJudge._score`` 的注释）。
    Hatchet 任务直接 ``await run_once(...)``，命令行脚本在自己进程里用 ``asyncio.run`` 桥接。
    """

    from app.core.config import settings

    return await run_side_evidence(
        cases=cases,
        judge=await build_judge(),
        retrieve=build_retriever(),
        out_dir=out_dir,
        run_id=run_id,
        limit=limit,
        tenant_id=tenant_id,
        concurrency=settings.SIDE_EVIDENCE_CONCURRENCY,
    )


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
