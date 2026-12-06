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

import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import time
from typing import Any, Mapping, Sequence

# 彻底关闭 ragas 内置遥测上报：ragas._analytics.track() 会在异步指标/嵌入方法里执行同步阻塞
# requests.post(telemetry.ragas.io)，在国内网络环境下会直接卡死 Worker asyncio 事件循环数十秒。
os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")

import structlog

from app.services.result_collapse import MAX_UNIT_CHARS_DEFAULT
from app.services.side_evidence import (
    RetrievalBundle,
    normalize_ragas_endpoints,
    run_multi_endpoint_side_evidence,
)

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
        extra_body: dict[str, Any] | None = None,
        metrics_parallel: bool = True,
    ) -> None:
        self._model = model
        self._precision = precision
        self._recall = recall
        self._faithfulness = faithfulness
        self._answer_relevancy = answer_relevancy
        self._client = client
        self._extra_body = extra_body
        self._metrics_parallel = metrics_parallel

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

    async def generate_reference_answer(self, question: str, contexts: Sequence[str]) -> str:
        """离线专用固定参考回答生成（仅评测轨调用）。"""

        if self._client is None or not contexts:
            return ""
        joined = "\n\n".join(f"[{i + 1}] {ctx}" for i, ctx in enumerate(contexts))
        kwargs: dict[str, Any] = {
            "model": self._model,
            "temperature": 0.0,
            "max_tokens": 1024,
            "messages": [
                {"role": "system", "content": _REFERENCE_GEN_SYSTEM},
                {"role": "user", "content": f"问题：{question}\n\n检索上下文：\n{joined}"},
            ],
        }
        if self._extra_body:
            kwargs["extra_body"] = self._extra_body
        completion = await self._client.chat.completions.create(**kwargs)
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

    async def context_precision_detailed(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> tuple[float | None, list[dict[str, Any]] | None]:
        """评判 Context Precision 并保留每条切片的 verdict 与裁判理由（开启并行时逐切片并发调用）。"""

        if self._precision is None or not question or not reference or not contexts:
            return await self.context_precision(
                question=question, contexts=contexts, reference=reference
            ), None
        try:
            from ragas.metrics.collections.context_precision.util import (
                ContextPrecisionInput,
                ContextPrecisionOutput,
            )

            prompt_obj = getattr(self._precision, "prompt", None)
            llm_obj = getattr(self._precision, "llm", None)
            calc_ap = getattr(self._precision, "_calculate_average_precision", None)
            if prompt_obj is None or llm_obj is None or not callable(calc_ap):
                return await self.context_precision(
                    question=question, contexts=contexts, reference=reference
                ), None

            async def _judge_chunk(idx: int, ctx: str) -> tuple[int, dict[str, Any]]:
                input_data = ContextPrecisionInput(question=question, context=ctx, answer=reference)
                prompt_str = prompt_obj.to_string(input_data)
                out = await llm_obj.agenerate(prompt_str, ContextPrecisionOutput)
                verdict = 1 if int(getattr(out, "verdict", 0) or 0) else 0
                reason = str(getattr(out, "reason", "") or "").strip()
                return verdict, {"rank": idx + 1, "verdict": verdict, "reason": reason}

            if self._metrics_parallel and len(contexts) > 1:
                pairs = list(
                    await asyncio.gather(*(_judge_chunk(i, c) for i, c in enumerate(contexts)))
                )
            else:
                pairs = [await _judge_chunk(i, c) for i, c in enumerate(contexts)]

            verdicts = [p[0] for p in pairs]
            details = [p[1] for p in pairs]
            score = float(calc_ap(verdicts))
            if score != score:
                return None, details
            return score, details
        except ImportError:
            return await self.context_precision(
                question=question, contexts=contexts, reference=reference
            ), None

    async def context_recall(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None:
        return await self._score(
            self._recall,
            user_input=question,
            retrieved_contexts=list(contexts),
            reference=reference,
        )

    async def context_recall_detailed(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> tuple[float | None, list[dict[str, Any]] | None]:
        """评判 Context Recall 并保留标准答案每个原子陈述句的覆盖判定与裁判理由。"""

        if self._recall is None or not question or not reference or not contexts:
            return await self.context_recall(
                question=question, contexts=contexts, reference=reference
            ), None
        try:
            from ragas.metrics.collections.context_recall.util import (
                ContextRecallInput,
                ContextRecallOutput,
            )

            prompt_obj = getattr(self._recall, "prompt", None)
            llm_obj = getattr(self._recall, "llm", None)
            if prompt_obj is None or llm_obj is None:
                return await self.context_recall(
                    question=question, contexts=contexts, reference=reference
                ), None

            context_str = "\n".join(contexts)
            input_data = ContextRecallInput(
                question=question, context=context_str, answer=reference
            )
            prompt_str = prompt_obj.to_string(input_data)
            out = await llm_obj.agenerate(prompt_str, ContextRecallOutput)
            classifications = list(getattr(out, "classifications", None) or [])
            if not classifications:
                return None, []
            details: list[dict[str, Any]] = [
                {
                    "statement": str(getattr(c, "statement", "") or "").strip(),
                    "attributed": 1 if int(getattr(c, "attributed", 0) or 0) else 0,
                    "reason": str(getattr(c, "reason", "") or "").strip(),
                }
                for c in classifications
            ]
            score = sum(int(item["attributed"]) for item in details) / len(details)
            return float(score), details
        except ImportError:
            return await self.context_recall(
                question=question, contexts=contexts, reference=reference
            ), None

    async def faithfulness(
        self, *, question: str, contexts: Sequence[str], response: str
    ) -> float | None:
        return await self._score(
            self._faithfulness,
            user_input=question,
            retrieved_contexts=list(contexts),
            response=response,
        )

    async def faithfulness_detailed(
        self, *, question: str, contexts: Sequence[str], response: str
    ) -> tuple[float | None, list[dict[str, Any]] | None]:
        """评判 Faithfulness 并保留模型回答每条原子论断的 NLI 判定与裁判理由。"""

        if self._faithfulness is None or not question or not response or not contexts:
            return await self.faithfulness(
                question=question, contexts=contexts, response=response
            ), None
        create_stmts = getattr(self._faithfulness, "_create_statements", None)
        create_verdicts = getattr(self._faithfulness, "_create_verdicts", None)
        compute_score = getattr(self._faithfulness, "_compute_score", None)
        if not (callable(create_stmts) and callable(create_verdicts) and callable(compute_score)):
            return await self.faithfulness(
                question=question, contexts=contexts, response=response
            ), None

        statements = await create_stmts(question, response)
        if not statements:
            return None, []
        context_str = "\n".join(contexts)
        verdicts_out = await create_verdicts(statements, context_str)
        raw_items = list(getattr(verdicts_out, "statements", None) or [])
        details = [
            {
                "statement": str(getattr(item, "statement", "") or "").strip(),
                "verdict": 1 if int(getattr(item, "verdict", 0) or 0) else 0,
                "reason": str(getattr(item, "reason", "") or "").strip(),
            }
            for item in raw_items
        ]
        score = float(compute_score(verdicts_out))
        if score != score:
            return None, details
        return score, details

    async def answer_relevancy(self, *, question: str, response: str) -> float | None:
        return await self._score(
            self._answer_relevancy,
            user_input=question,
            response=response,
        )

    async def answer_relevancy_detailed(
        self, *, question: str, response: str
    ) -> tuple[float | None, dict[str, Any] | None]:
        """评判 Answer Relevancy 并保留反推问题、noncommittal 标记与逐句语义相似度。"""

        if self._answer_relevancy is None or not question or not response:
            return await self.answer_relevancy(question=question, response=response), None
        try:
            import numpy as np
            from ragas.metrics.collections.answer_relevancy.util import (
                AnswerRelevanceInput,
                AnswerRelevanceOutput,
            )

            prompt_obj = getattr(self._answer_relevancy, "prompt", None)
            llm_obj = getattr(self._answer_relevancy, "llm", None)
            emb_obj = getattr(self._answer_relevancy, "embeddings", None)
            strictness = max(1, int(getattr(self._answer_relevancy, "strictness", 3) or 3))
            if prompt_obj is None or llm_obj is None or emb_obj is None:
                return await self.answer_relevancy(question=question, response=response), None

            prompt_str = prompt_obj.to_string(AnswerRelevanceInput(response=response))

            async def _gen_one() -> Any:
                return await llm_obj.agenerate(prompt_str, AnswerRelevanceOutput)

            if self._metrics_parallel and strictness > 1:
                outs = list(await asyncio.gather(*(_gen_one() for _ in range(strictness))))
            else:
                outs = [await _gen_one() for _ in range(strictness)]

            generated_questions: list[str] = []
            noncommittal_flags: list[bool] = []
            for out in outs:
                q_text = str(getattr(out, "question", "") or "").strip()
                if q_text:
                    generated_questions.append(q_text)
                    noncommittal_flags.append(bool(getattr(out, "noncommittal", 0)))

            if not generated_questions:
                return 0.0, {"all_noncommittal": True, "generated_questions": []}

            all_noncommittal = all(noncommittal_flags)
            q_vec_raw, gen_vecs_raw = await asyncio.gather(
                emb_obj.aembed_text(question),
                emb_obj.aembed_texts(generated_questions),
            )
            question_vec = np.asarray(q_vec_raw).reshape(1, -1)
            gen_question_vec = np.asarray(gen_vecs_raw).reshape(len(generated_questions), -1)
            norm = np.linalg.norm(gen_question_vec, axis=1) * np.linalg.norm(question_vec, axis=1)
            norm = np.where(norm == 0, 1e-12, norm)
            cosine_sim = np.dot(gen_question_vec, question_vec.T).reshape(-1) / norm
            score = float(cosine_sim.mean() * int(not all_noncommittal))
            details = {
                "all_noncommittal": all_noncommittal,
                "generated_questions": [
                    {
                        "question": gq,
                        "noncommittal": nc,
                        "similarity": round(float(sim), 4),
                    }
                    for gq, nc, sim in zip(
                        generated_questions, noncommittal_flags, cosine_sim.tolist(), strict=False
                    )
                ],
            }
            if score != score:
                return None, details
            return score, details
        except ImportError:
            return await self.answer_relevancy(question=question, response=response), None


#: 各预设供应商的默认兼容地址（当 model_configs.base_url 留空时使用，绝不能因为 base_url 为空而丢弃库里有效的 api_key）。
_VENDOR_DEFAULT_BASE_URLS: dict[str, str] = {
    "ark": "https://ark.cn-beijing.volces.com/api/v3",
    "deepseek": "https://api.deepseek.com/v1",
    "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "openai": "https://api.openai.com/v1",
}
ARK_DEFAULT_BASE_URL = _VENDOR_DEFAULT_BASE_URLS["ark"]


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
    provider_name = ""
    try:
        async with AsyncSessionLocal() as db:
            spec = await model_config_service.resolve_role_config(
                f"{SCENE_LOOKUP_PREFIX}ragas_eval", db=db
            )
        if spec is not None and spec.model and spec.api_key:
            model = spec.model
            api_key = spec.api_key
            provider_name = spec.provider.strip().lower()
            base_url = (
                spec.base_url.strip()
                or _VENDOR_DEFAULT_BASE_URLS.get(provider_name, "")
                or ARK_DEFAULT_BASE_URL
            )
    except Exception as exc:  # noqa: BLE001 - 读配置失败不该让旁证整轮跑不了
        logger.warning("side_evidence_model_config_unreadable", error=type(exc).__name__)

    if not (model and api_key):
        base_url = settings.LLM_BASE_URL or ARK_DEFAULT_BASE_URL
        model = settings.LLM_MODEL
        api_key = getattr(settings, "ARK_API_KEY", "")
        provider_name = "ark" if "volces.com" in (base_url or "") else ""
        logger.warning("side_evidence_judge_falls_back_to_env", model=model, has_key=bool(api_key))

    judge_timeout = max(15, int(getattr(settings, "SIDE_EVIDENCE_JUDGE_TIMEOUT_SECONDS", 120)))
    judge_max_tokens = max(1024, int(getattr(settings, "SIDE_EVIDENCE_JUDGE_MAX_TOKENS", 8192)))
    metrics_parallel = bool(getattr(settings, "SIDE_EVIDENCE_METRICS_PARALLEL", True))

    client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=judge_timeout)
    # 火山方舟思考模型在默认 max_tokens=1024 下会把预算耗尽在思考链里导致 IncompleteOutputException，
    # 显式放大 max_tokens 并在 ark 供应商下关闭思考模式（与 app/providers/llm 同口径）。
    llm_kwargs: dict[str, Any] = {"max_tokens": judge_max_tokens}
    extra_body: dict[str, Any] | None = None
    if provider_name == "ark" or "volces.com" in (base_url or ""):
        extra_body = {"thinking": {"type": "disabled"}}
        llm_kwargs["extra_body"] = extra_body
    llm = llm_factory(model, client=client, **llm_kwargs)
    faith_metric = None
    rel_metric = None
    try:
        from ragas.metrics.collections import Faithfulness

        faith_metric = Faithfulness(llm=llm)
    except Exception:  # noqa: BLE001
        faith_metric = None
    try:
        from ragas.embeddings import embedding_factory
        from ragas.metrics.collections import AnswerRelevancy

        emb_api_key = str(settings.MODEL_API_KEY or api_key or "")
        emb_base_url = str(settings.MODEL_BASE_URL or base_url or "")
        emb_model = settings.EMBEDDING_MODEL or "text-embedding-v3"
        emb_client = AsyncOpenAI(base_url=emb_base_url, api_key=emb_api_key, timeout=judge_timeout)
        ragas_embeddings = embedding_factory("openai", model=emb_model, client=emb_client)
        rel_metric = AnswerRelevancy(llm=llm, embeddings=ragas_embeddings)
    except Exception:  # noqa: BLE001
        rel_metric = None
    precision_metric = ContextPrecisionWithReference(llm=llm)
    try:
        from ragas.metrics.collections.context_precision.util import (
            ContextPrecisionInput,
            ContextPrecisionOutput,
            ContextPrecisionPrompt,
        )

        class _MultiChunkContextPrecisionPrompt(ContextPrecisionPrompt):
            """校准后的多段拼合 Context Precision 提示词。

            默认英文提示词容易让严格裁判模型要求「单条切片独自覆盖完整答案」，导致多跳/对比题里
            每一条精准命中的分节切片都被误判为 verdict=0。此处明确：只要该切片直接提供了参考答案中
            任意关键事实、数值、条件或子部分，即判 verdict=1。
            """

            instruction = (
                "Given a question, a reference answer, and a single retrieved context chunk, "
                "verify whether this context chunk is useful for arriving at the reference answer. "
                "IMPORTANT: For multi-part, comparison, or multi-hop questions, the reference answer "
                "is assembled from multiple chunks. Give verdict=1 if this context directly supports "
                "ANY key fact, number, rule, condition, or sub-part of the reference answer "
                "(it does NOT need to cover the entire answer by itself). "
                "Give verdict=0 ONLY if the context is irrelevant, off-topic, or provides no fact "
                "reflected in the reference answer. Output JSON with reason and verdict (1 or 0)."
            )
            examples = [
                (
                    ContextPrecisionInput(
                        question="无理由退款、质量问题退款的申请时限和审核时限分别是多少？",
                        context="## 退款审核时限\n提交申请后，审核在 2 个工作日内完成。材料不全时审核会挂起并通知补充。",
                        answer="无理由退款须在签收次日零点起 7 天内提出，质量问题退款时限为 30 天，审核在 2 个工作日内完成。",
                    ),
                    ContextPrecisionOutput(
                        reason="该切片直接给出了参考答案中「审核在 2 个工作日内完成」这一关键子事实；多问句答案由多条切片共同拼合，因此该切片有效。",
                        verdict=1,
                    ),
                ),
                (
                    ContextPrecisionInput(
                        question="无理由退款、质量问题退款的申请时限和审核时限分别是多少？",
                        context="## 设备供电设计\n标准款与增强款使用外置适配器，机架款使用内置双电源模块。",
                        answer="无理由退款须在签收次日零点起 7 天内提出，质量问题退款时限为 30 天，审核在 2 个工作日内完成。",
                    ),
                    ContextPrecisionOutput(
                        reason="该切片讨论设备供电设计，与退款规则和参考答案完全无关。",
                        verdict=0,
                    ),
                ),
            ]

        precision_metric.prompt = _MultiChunkContextPrecisionPrompt()
    except Exception:  # noqa: BLE001
        pass

    return RagasJudge(
        model=model,
        precision=precision_metric,
        recall=ContextRecall(llm=llm),
        faithfulness=faith_metric,
        answer_relevancy=rel_metric,
        client=client,
        extra_body=extra_body,
        metrics_parallel=metrics_parallel,
    )


def _preferred_eval_scopes_for_dataset(dataset_id: str | None) -> list[tuple[str, str]]:
    """按 ``dataset_id`` 解析优先使用的 ``(kb_id, es_index_name)`` 隔离索引候选序列。

    若 ``dataset_id`` 在内置注册表中共享某套标准评测集语料（如 ``ragas-hard-v1`` 共享
    ``hard-distractor-v1`` 的 114 篇高干扰语料），直接复用该标准评测集的隔离知识库与独立 ES 索引。
    """

    from app.eval.isolation import eval_index_name, eval_kb_id
    from app.eval.registry import BUILTIN_DATASETS, DEFAULT_BUILTIN_DATASET_ID, get_builtin_dataset

    scope_dataset_ids: list[str] = []
    spec = get_builtin_dataset(dataset_id) if dataset_id else None
    if spec is not None:
        target_dir = spec.corpus_dir.resolve()
        for std_id, std_spec in BUILTIN_DATASETS.items():
            if std_spec.track == "standard" and std_spec.corpus_dir.resolve() == target_dir:
                scope_dataset_ids.append(std_id)
        if spec.dataset_id not in scope_dataset_ids:
            scope_dataset_ids.append(spec.dataset_id)
    elif dataset_id:
        scope_dataset_ids.append(dataset_id)

    if DEFAULT_BUILTIN_DATASET_ID not in scope_dataset_ids:
        scope_dataset_ids.append(DEFAULT_BUILTIN_DATASET_ID)

    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for ds_key in scope_dataset_ids:
        for strategy in ("structure", "size"):
            kb_id = eval_kb_id(ds_key, strategy)
            if kb_id in seen:
                continue
            seen.add(kb_id)
            pairs.append((kb_id, eval_index_name(ds_key, strategy)))
    return pairs


def build_retriever(
    query_variant: str = "rewrite",
    *,
    endpoint: str | None = None,
    dataset_id: str | None = None,
):
    """进程内真实链路：按指定接口（retrieve/rewrite/decompose/research）返回真实召回片段正文。

    按 ``dataset_id`` 路由至对应语料的隔离知识库与独立 ES 索引（例如 ``ragas-hard-v1`` 路由至
    ``eval-hard-distractor-v1-structure`` + ``rag_chunks_eval_hard-distractor-v1_structure``），
    并通过 ``pinned_eval_index`` 保证关键词 BM25 通道与向量通道落在同一套隔离索引内。
    """

    from contextlib import nullcontext

    from sqlalchemy import select

    from app.core.config import settings
    from app.core.exceptions import AppError, ErrorCode
    from app.db.async_session import AsyncSessionLocal
    from app.eval.isolation import pinned_eval_index
    from app.models.knowledge_base import KnowledgeBase
    from app.providers.upstream_errors import extract_upstream_error
    from app.services.decompose_gate import decompose_retrieve
    from app.services.eval_manifest import load_manifest
    from app.services.rag_service import retrieve
    from app.services.research_gate import research_retrieve
    from app.services.retrieval_options import RetrievalOptions

    target_endpoint = normalize_ragas_endpoints(
        endpoints=[endpoint] if endpoint else None,
        query_variant=query_variant,
    )[0]

    preferred_scopes = _preferred_eval_scopes_for_dataset(dataset_id)

    manifest_kb_ids: list[str] = []
    try:
        layouts, _empty_kb_id = load_manifest()
        manifest_kb_ids = [layout.kb_id for layout in layouts]
    except Exception:  # noqa: BLE001
        manifest_kb_ids = []

    resolved_target: tuple[list[str], str | None] | None = None

    async def _resolve_kb_and_index(db: Any) -> tuple[list[str], str | None]:
        nonlocal resolved_target
        if resolved_target is not None:
            return resolved_target
        rows = (
            (
                await db.execute(
                    select(KnowledgeBase.id).where(
                        KnowledgeBase.tenant_id == settings.DEV_TENANT_ID
                    )
                )
            )
            .scalars()
            .all()
        )
        existing = set(rows)
        for kb_candidate, es_index in preferred_scopes:
            if kb_candidate in existing:
                resolved_target = ([kb_candidate], es_index)
                return resolved_target
        valid_manifest = [kb_id for kb_id in manifest_kb_ids if kb_id in existing]
        if valid_manifest:
            resolved_target = (valid_manifest, None)
            return resolved_target
        resolved_target = (list(rows[:1]) if rows else manifest_kb_ids, None)
        return resolved_target

    def _chunk_meta_from_dict(idx: int, chunk: Mapping[str, Any]) -> dict[str, Any]:
        content = str(chunk.get("content") or "")
        score_val = chunk.get("rerank_score")
        if score_val is None:
            score_val = chunk.get("score")
        return {
            "rank": idx + 1,
            "chunk_id": str(chunk.get("chunk_id") or chunk.get("id") or ""),
            "document": str(
                chunk.get("document_title") or chunk.get("title") or chunk.get("document_id") or ""
            ),
            "heading_path": str(chunk.get("heading_path") or ""),
            "score": round(float(score_val), 4) if isinstance(score_val, (int, float)) else None,
            "char_len": len(content),
        }

    def _chunk_meta_from_obj(idx: int, item: Any) -> dict[str, Any]:
        content = str(getattr(item, "content", "") or "")
        score_val = getattr(item, "rerank_score", None)
        if score_val is None:
            score_val = getattr(item, "score", None)
        return {
            "rank": idx + 1,
            "chunk_id": str(getattr(item, "chunk_id", "") or getattr(item, "id", "") or ""),
            "document": str(
                getattr(item, "document_title", "")
                or getattr(item, "title", "")
                or getattr(item, "document_id", "")
                or ""
            ),
            "heading_path": str(getattr(item, "heading_path", "") or ""),
            "score": round(float(score_val), 4) if isinstance(score_val, (int, float)) else None,
            "char_len": len(content),
        }

    async def _run(question: str) -> RetrievalBundle:
        started = time.perf_counter()
        options = RetrievalOptions(
            mode="hybrid",
            top_k=settings.TOP_K,
            fold_to_sections=True,
            expand_table_rows=True,
            max_unit_chars=MAX_UNIT_CHARS_DEFAULT,
            rerank=settings.RERANK_ENABLED,
        )
        async with AsyncSessionLocal() as db:
            kb_ids, es_index = await _resolve_kb_and_index(db)
            index_ctx = pinned_eval_index(es_index) if es_index else nullcontext()
            with index_ctx:
                return await _run_with_db(db, kb_ids, question, options, started)

    async def _run_with_db(
        db: Any,
        kb_ids: list[str],
        question: str,
        options: Any,
        started: float,
    ) -> RetrievalBundle:
        if target_endpoint == "decompose":
            response = await decompose_retrieve(
                db,
                tenant_id=settings.DEV_TENANT_ID,
                kb_ids=kb_ids,
                query=question,
                options=options,
                write_trace=False,
            )
            latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
            raw_chunks = response.get("retrieved_chunks") or []
            ret_meta = (response.get("metadata") or {}).get("retrieval") or {}
            decomp = ret_meta.get("decomposition") or {}
            raw_sub_results = response.get("sub_results") or []
            sub_results_meta = [
                {
                    "sub_query": str(sr.get("sub_query") or ""),
                    "degraded_reason": sr.get("degraded_reason"),
                    "chunks": [
                        _chunk_meta_from_dict(ci, sc)
                        for ci, sc in enumerate(sr.get("chunks") or [])
                        if isinstance(sc, Mapping)
                    ],
                }
                for sr in raw_sub_results
                if isinstance(sr, Mapping)
            ]
            trace: dict[str, Any] = {
                "endpoint": "decompose",
                "action": decomp.get("action"),
                "rewritten_query": decomp.get("rewritten_query"),
                "sub_queries": list(decomp.get("queries") or []),
                "sub_results": sub_results_meta,
                "rerank": bool(options.rerank),
                "latency_ms": latency_ms,
            }
            return RetrievalBundle(
                contexts=[str(c.get("content") or "") for c in raw_chunks],
                trace=trace,
                chunks=[_chunk_meta_from_dict(i, c) for i, c in enumerate(raw_chunks)],
            )
        if target_endpoint == "research":
            captured_outcomes: list[Any] = []
            research_data = await research_retrieve(
                db,
                tenant_id=settings.DEV_TENANT_ID,
                kb_ids=kb_ids,
                query=question,
                options=options,
                on_outcome=captured_outcomes.append,
                write_trace=False,
            )
            latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
            materials = list(research_data.materials or [])
            outcome = captured_outcomes[0] if captured_outcomes else None
            plan = getattr(research_data, "plan", None)
            plan_points = [
                str(getattr(p, "text", "") or "")
                for p in (getattr(plan, "points", None) or [])
                if getattr(p, "text", "")
            ]
            plan_points_detail = (
                [
                    {
                        "point_id": p.point_id,
                        "text": p.text,
                        "depends_on": list(getattr(p, "depends_on", ()) or ()),
                    }
                    for p in (outcome.points or ())
                ]
                if outcome is not None
                else [
                    {
                        "point_id": str(getattr(p, "point_id", f"A{i + 1}")),
                        "text": str(getattr(p, "text", "") or ""),
                        "depends_on": [],
                    }
                    for i, p in enumerate(getattr(plan, "points", None) or [])
                ]
            )
            plan_queries = [
                str(getattr(q, "query", "") or q)
                for q in (getattr(plan, "queries", None) or [])
                if q
            ]
            plan_queries_detail = (
                [
                    {
                        "point_id": q.point_id,
                        "query": q.query,
                        "round": q.round,
                        "reason": getattr(q, "reason", None),
                    }
                    for q in (outcome.queries or ())
                ]
                if outcome is not None
                else [
                    {
                        "point_id": str(getattr(q, "point_id", "")),
                        "query": str(getattr(q, "query", "") or q),
                        "round": int(getattr(q, "round", 1) or 1),
                        "reason": getattr(q, "reason", None),
                    }
                    for q in (getattr(plan, "queries", None) or [])
                ]
            )
            cov = getattr(research_data, "coverage", None)
            gaps = list(getattr(cov, "gaps", None) or [])
            coverage_points = (
                [
                    {
                        "point_id": v.point_id,
                        "status": v.status,
                        "evidence_ids": list(getattr(v, "evidence_ids", ()) or ()),
                        "bridge_fact": getattr(v, "extracted_fact", None) or None,
                    }
                    for v in (outcome.coverage or ())
                ]
                if outcome is not None
                else [
                    {
                        "point_id": str(getattr(cp_item, "point_id", "")),
                        "status": str(getattr(cp_item, "status", "unknown")),
                        "evidence_ids": list(getattr(cp_item, "evidence_ids", None) or []),
                        "bridge_fact": None,
                    }
                    for cp_item in (getattr(cov, "points", None) or [])
                ]
            )
            rounds = getattr(research_data, "rounds", None)
            rmeta = getattr(research_data, "metadata", None)
            raw_citations = list(getattr(research_data, "citations", None) or [])
            serialized_citations = [
                c.model_dump(mode="json")
                if hasattr(c, "model_dump")
                else (dict(c) if isinstance(c, Mapping) else {"text": str(c)})
                for c in raw_citations
            ]
            raw_stop_reason = getattr(rmeta, "stop_reason", None)
            trace = {
                "endpoint": "research",
                "route": getattr(outcome, "route", None),
                "plan_reason": getattr(outcome, "plan_reason", None),
                "rewritten_query": getattr(outcome, "rewritten_query", None),
                "stop_reason": getattr(raw_stop_reason, "value", raw_stop_reason),
                "evidence_state": getattr(rmeta, "evidence_state", None),
                "model_calls": getattr(rmeta, "model_calls", None),
                "searches": getattr(rounds, "searches", None),
                "followup_rounds": getattr(rounds, "followup", None),
                "plan_points": plan_points,
                "plan_points_detail": plan_points_detail,
                "plan_queries": plan_queries,
                "plan_queries_detail": plan_queries_detail,
                "coverage_points": coverage_points,
                "hops": list(getattr(outcome, "hop_trace", ()) or ()),
                "gaps": gaps,
                "research_answer": getattr(research_data, "answer", None),
                "citations": serialized_citations,
                "rerank": bool(options.rerank),
                "latency_ms": latency_ms,
            }
            return RetrievalBundle(
                contexts=[str(getattr(item, "content", "") or "") for item in materials],
                trace=trace,
                chunks=[_chunk_meta_from_obj(i, item) for i, item in enumerate(materials)],
            )
        ret_response: dict[str, Any] | None = None
        max_attempts = 2 if target_endpoint == "rewrite" else 1
        for attempt in range(max_attempts):
            try:
                ret_response = await retrieve(
                    db,
                    tenant_id=settings.DEV_TENANT_ID,
                    write_trace=False,
                    kb_ids=kb_ids,
                    query=question,
                    options=options,
                    query_variant="direct" if target_endpoint == "retrieve" else "rewrite",
                )
                break
            except AppError as exc:
                upstream_info = extract_upstream_error(exc)
                is_fatal = bool(upstream_info and upstream_info.is_fatal)
                if (
                    attempt + 1 < max_attempts
                    and exc.code == ErrorCode.MODEL_CALL_FAILED
                    and not is_fatal
                ):
                    logger.warning(
                        "side_evidence_rewrite_transient_retry",
                        attempt=attempt + 1,
                    )
                    await asyncio.sleep(1.0)
                    continue
                raise
        assert ret_response is not None
        latency_ms = round((time.perf_counter() - started) * 1000.0, 1)
        raw_chunks = ret_response.get("retrieved_chunks") or []
        ret_meta = (ret_response.get("metadata") or {}).get("retrieval") or {}
        q_opt = ret_meta.get("query_optimization") or {}
        trace = {
            "endpoint": target_endpoint,
            "mode": options.mode,
            "rerank": bool(options.rerank),
            "action": q_opt.get("action"),
            "rewritten_query": q_opt.get("rewritten_query"),
            "recall_queries": list(q_opt.get("recall_queries") or []),
            "latency_ms": latency_ms,
        }
        return RetrievalBundle(
            contexts=[str(c.get("content") or "") for c in raw_chunks],
            trace=trace,
            chunks=[_chunk_meta_from_dict(i, c) for i, c in enumerate(raw_chunks)],
        )

    return _run


async def run_once(
    *,
    cases: Sequence[dict[str, Any]],
    out_dir: Path | None = None,
    run_id: str,
    limit: int | None = None,
    tenant_id: str | None = None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    dataset_fingerprint: str | None = None,
    query_variant: str = "rewrite",
    endpoints: Sequence[str] | None = None,
    on_progress: Any = None,
    on_complete: Any = None,
) -> dict[str, Any]:
    """一次完整跑批：装配裁判与多接口召回 → 跑 → 写库（或按需落盘）。控制台触发与命令行共用这一条。"""

    from app.core.config import settings

    ordered_endpoints = normalize_ragas_endpoints(endpoints=endpoints, query_variant=query_variant)
    judge = await build_judge()
    retrievers = {
        ep: build_retriever(endpoint=ep, dataset_id=dataset_id) for ep in ordered_endpoints
    }
    return await run_multi_endpoint_side_evidence(
        cases=cases,
        judge=judge,
        retrievers=retrievers,
        endpoints=ordered_endpoints,
        out_dir=out_dir,
        run_id=run_id,
        limit=limit,
        tenant_id=tenant_id,
        concurrency=settings.SIDE_EVIDENCE_CONCURRENCY,
        metrics_parallel=settings.SIDE_EVIDENCE_METRICS_PARALLEL,
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        dataset_fingerprint=dataset_fingerprint,
        on_progress=on_progress,
        on_complete=on_complete,
    )


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
