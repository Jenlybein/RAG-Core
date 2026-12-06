"""语义旁证：用 LLM 裁判跑固定 50 题子集，出 CP / CR（#109）。

**它是旁证，不是门禁**（ADR-0021 决策 5、GLOSSARY「旁证指标」）：裁判有随机性，同一份
结果两次打分可能不同，所以它**只提示、不阻断**。门禁是另一条路——ragas 的 ID 版双指标，
只吃两串 chunk id，零裁判、可复现（#107）。

三件事因此必须写在这里，而不是散在脚本里：

1. **裁判模型是度量衡，换一次就是换一把尺子。** 报告必须写明模型名，并在与上一份可比
   的报告里核对；换模型的结果标注「不可比」，绝不与旧数字并排放着让人误以为同尺。
2. **失败要留痕，不许悄悄变成 0 分。** 裁判超时 / 限流 / 返回不合法时，这道题记为
   ``error`` 并**从平均里排除**（不是按 0 分算）——把「裁判没评」算成「检索很烂」，
   会让一次账单问题看起来像一次检索退化。
3. **原文只在这里路过，不落库。** 裁判要读召回片段的正文，那是运行时内存里的东西；
   本模块不写任何正文到业务库（产物落 ``eval/runs/``，那是不进 git 的文件区）。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from app.utils.report_format import as_metric

#: 旁证子集固定 50 题（#98 已定）。少于这个数不是「跑得快」，是「另一把尺子」。
SIDE_EVIDENCE_CASE_COUNT = 50

#: RAGAS 语义评测支持的四大数据面接口（按检索复杂度升序排列）。
RAGAS_ENDPOINTS: tuple[str, ...] = ("retrieve", "rewrite", "decompose", "research")

#: 接口中文标签（用于 Markdown 报告与状态回显）。
RAGAS_ENDPOINT_LABELS: dict[str, str] = {
    "retrieve": "普通检索 (/rag/retrieve)",
    "rewrite": "改写检索 (/rag/rewrite-retrieve)",
    "decompose": "拆解检索 (/rag/decompose)",
    "research": "深度研究 (/rag/research)",
}


def normalize_ragas_endpoints(
    endpoints: Sequence[str] | None = None,
    query_variant: str | None = None,
) -> list[str]:
    """把入参 ``endpoints`` / 旧 ``query_variant`` 归一化为规范有序的接口列表。"""

    if endpoints:
        seen: set[str] = set()
        for raw in endpoints:
            val = str(raw or "").strip().lower()
            if val == "direct":
                val = "retrieve"
            if val in RAGAS_ENDPOINTS:
                seen.add(val)
        ordered = [ep for ep in RAGAS_ENDPOINTS if ep in seen]
        if ordered:
            return ordered
    variant = str(query_variant or "rewrite").strip().lower()
    if variant == "direct" or variant == "retrieve":
        return ["retrieve"]
    if variant in RAGAS_ENDPOINTS:
        return [variant]
    return ["rewrite"]


class Judge(Protocol):
    """裁判的最小形状：给定问题、召回片段、参考答案，返回 0~1 或 ``None``（没评上）。

    ``None`` 与 0.0 的差别是这张票最容易被做错的一处：前者是「裁判没给出结论」，
    后者是「裁判明确说完全不相关」。混同之后，一次限流就能让报告看起来像检索崩了。
    """

    @property
    def model(self) -> str:
        """裁判模型名（含大版本即可；报告里要能一眼看出换没换尺子）。"""

    async def context_precision(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None: ...

    async def context_recall(
        self, *, question: str, contexts: Sequence[str], reference: str
    ) -> float | None: ...


@dataclass(frozen=True)
class RetrievalBundle:
    """检索器返回的结构化包：原文片段仅在内存中交给裁判，元数据与轨迹可落盘用于明细复盘。"""

    contexts: Sequence[str]
    trace: dict[str, Any] | None = None
    chunks: list[dict[str, Any]] | None = None


@dataclass(frozen=True)
class CaseResult:
    """一道 RAGAS 语义评测题的结果事实。任意维度为 ``None`` 表示裁判未评上（排除出分母）。"""

    id: str
    type: str
    question: str
    cp: float | None
    cr: float | None
    faithfulness: float | None = None
    answer_relevancy: float | None = None
    response: str = ""
    reference: str = ""
    error: str | None = None
    retrieval_trace: dict[str, Any] | None = None
    retrieved_chunks: list[dict[str, Any]] | None = None
    judge_details: dict[str, Any] | None = None

    @property
    def scored(self) -> bool:
        return any(
            val is not None for val in (self.cp, self.cr, self.faithfulness, self.answer_relevancy)
        )


#: 判分全部失败时的原因分类。顺序即优先级：**额度优先于凭据**——一轮里同时凑齐两件事时，
#: 「去查 Key」会把一个其实只是等额度的账号拖去翻配置。
_QUOTA_MARKERS = (
    "AccountQuotaExceeded",
    "HTTP 429",
    "code: 429",
    "status 429",
    "TooManyRequests",
    "quota",
)
_AUTH_MARKERS = ("401", "403", "Unauthorized", "invalid_api_key", "AuthenticationError")
#: 供应商在 429 里会写恢复时间（`reset at 2026-11-16 00:00:00 +0800 CST`）。
#: 抽取是**尽力而为**：抽不到就不提时间，绝不让它是这条诊断的前提。
_RESET_AT = re.compile(r"reset at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} [+-]\d{4})")


def diagnose_all_unscored(errors: Sequence[str]) -> str:
    """一道题都没评上时，按**真实原因**给出一句话。

    为什么需要它（真实事故）：50 道题全部 429 `AccountQuotaExceeded`，而状态里写的是
    「检查裁判凭据 / 模型可用性」。于是人去翻 Key、翻 base_url、翻模型配置——全都不对，
    真正要做的是等额度恢复。同一类错误（把原因指错地方）在密钥那条路上也犯过。

    分类只做粗粒度，且**额度优先**：一轮里如果同时出现鉴权与额度问题，先说额度。
    """

    joined = " ".join(errors)
    if any(marker in joined for marker in _QUOTA_MARKERS):
        reset = _RESET_AT.search(joined)
        when = f"，额度将于 {reset.group(1)} 恢复" if reset else ""
        return (
            f"裁判配额已用尽（HTTP 429 AccountQuotaExceeded）{when}。"
            "这不是凭据或模型配置的问题：额度恢复前这道旁证取不到分数；"
            "门禁口径的 CP/CR（ID 匹配、不调 LLM）不受影响"
        )
    if any(marker in joined for marker in _AUTH_MARKERS):
        return (
            "裁判鉴权失败（401/403）：检查裁判模型的 API Key 与 base_url，"
            "以及模型配置里指向的那一项是否已停用"
        )
    return (
        "裁判一道题都没评上：逐题原因见 results.json 的 error 字段"
        "（常见原因：凭据 / 模型名 / 网络超时）"
    )


def aggregate(results: Sequence[CaseResult]) -> dict[str, Any]:
    """宏平均 + 分题型；**只对有效分数求平均**，未评分的题既不进分子也不进分母。

    这条口径与门禁那一侧同源（``#107`` 的「未评分不计入平均」），也是
    ``ACCEPTANCE.md`` 早就写过的教训：把 ``None`` 当 0 算，整体分会被一次裁判故障
    凭空拉低，读的人却以为是检索变差了。
    """

    def _mean(values: Sequence[float]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    def _of(items: Sequence[CaseResult]) -> dict[str, Any]:
        cps = [item.cp for item in items if item.cp is not None]
        crs = [item.cr for item in items if item.cr is not None]
        faiths = [item.faithfulness for item in items if item.faithfulness is not None]
        rels = [item.answer_relevancy for item in items if item.answer_relevancy is not None]
        return {
            "count": len(items),
            "scored": sum(1 for item in items if item.scored),
            "unscored": sum(1 for item in items if not item.scored),
            "context_precision": _mean(cps),
            "context_recall": _mean(crs),
            "faithfulness": _mean(faiths),
            "answer_relevancy": _mean(rels),
        }

    by_type = {
        type_name: _of([item for item in results if item.type == type_name])
        for type_name in sorted({item.type for item in results})
    }
    summary = _of(list(results))
    summary["by_type"] = by_type
    summary["errors"] = sorted(item.id for item in results if item.error)
    return summary


def build_report(
    *,
    run_id: str,
    judge_model: str,
    summary: Mapping[str, Any],
    results: Sequence[CaseResult],
    endpoints_detail: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """人读报告。第一行就是「这是评测、不阻断」与「哪把尺子」，防止被当成门禁读数。"""

    lines = [
        # 标题用「语义评测」而不是「语义旁证」：后者是**指标类型**（旁证指标 vs 门禁指标），
        # 是术语表里的内部分类；报告是给人读的，标题说人话，分类放在下面那句引用里。
        f"# 语义评测报告 · {run_id}",
        "",
        "> **旁证指标：只提示、不阻断。** 门禁是确定性口径（ragas ID 版 CP/CR，零裁判、"
        "同配置两跑一致），那一份在 `eval/baseline/` 里。",
        ">",
        f"> 裁判模型：`{judge_model}`。**换裁判 = 换尺子**：与不同模型的报告不可直接比较，"
        "报告里会标「不可比」。",
        "",
    ]

    if endpoints_detail and len(endpoints_detail) > 1:
        lines += [
            "## 多接口横向对比",
            "",
            "| 接口 | CP | CR | Faithfulness | Answer Relevancy | 已评分 |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for ep_entry in endpoints_detail:
            ep_name = str(ep_entry.get("endpoint") or "unknown")
            ep_label = RAGAS_ENDPOINT_LABELS.get(ep_name, ep_name)
            ep_sum = ep_entry.get("summary") or {}
            lines.append(
                f"| {ep_label} | {_fmt(ep_sum.get('context_precision'))} | "
                f"{_fmt(ep_sum.get('context_recall'))} | {_fmt(ep_sum.get('faithfulness'))} | "
                f"{_fmt(ep_sum.get('answer_relevancy'))} | "
                f"{ep_sum.get('scored', 0)}/{ep_sum.get('count', 0)} |"
            )
        lines.append("")

    lines += [
        "## 汇总",
        "",
        "| 指标 | 值 | 已评分 | 未评分 |",
        "| --- | --- | --- | --- |",
        f"| context_precision | {_fmt(summary.get('context_precision'))} | "
        f"{summary.get('scored')} | {summary.get('unscored')} |",
        f"| context_recall | {_fmt(summary.get('context_recall'))} | "
        f"{summary.get('scored')} | {summary.get('unscored')} |",
        f"| faithfulness | {_fmt(summary.get('faithfulness'))} | "
        f"{summary.get('scored')} | {summary.get('unscored')} |",
        f"| answer_relevancy | {_fmt(summary.get('answer_relevancy'))} | "
        f"{summary.get('scored')} | {summary.get('unscored')} |",
        "",
        "## 分题型",
        "",
        "| 题型 | CP | CR | Faithfulness | Answer Relevancy | 已评分 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for type_name, block in (summary.get("by_type") or {}).items():
        lines.append(
            f"| {type_name} | {_fmt(block.get('context_precision'))} | "
            f"{_fmt(block.get('context_recall'))} | {_fmt(block.get('faithfulness'))} | "
            f"{_fmt(block.get('answer_relevancy'))} | {block.get('scored')} |"
        )

    errors = [item for item in results if item.error]
    if errors:
        lines += [
            "",
            "## 裁判失败的题（**已从平均里排除**，不是 0 分）",
            "",
            "| 题 | 原因 |",
            "| --- | --- |",
        ]
        lines += [f"| {item.id} | {item.error} |" for item in errors]

    lines += [
        "",
        "## 复现",
        "",
        "```powershell",
        "uv run python scripts/eval_side_evidence.py",
        "```",
        "",
    ]
    return "\n".join(lines)


def _format_case_error(exc: Exception, *, stage: str | None = None) -> str:
    """把单题异常（尤其是携带上游状态码的 AppError）格式化为可读诊断串。"""

    prefix = f"[{stage}] " if stage else ""
    base = f"{type(exc).__name__}: {exc}"
    data = getattr(exc, "data", None)
    if isinstance(data, Mapping):
        raw_upstream = data.get("upstream")
        upstream: Mapping[str, Any] = raw_upstream if isinstance(raw_upstream, Mapping) else data
        parts: list[str] = []
        for key in ("provider", "status_code", "upstream_code", "code"):
            val = upstream.get(key)
            if val is not None and str(val).strip():
                parts.append(f"{key}={val}")
        if parts:
            return f"{prefix}{base} ({', '.join(parts)})"
    return f"{prefix}{base}"


def _fmt(value: Any) -> str:
    """报告里的分数渲染：``None`` 印成 ``n/a``，不是 0。"""

    return as_metric(value)


def _json_default(obj: Any) -> Any:
    """容错序列化：兼容 Pydantic 模型（如 ResearchCitation）、dataclass 与路径对象。"""

    model_dump = getattr(obj, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    if hasattr(obj, "__dataclass_fields__"):
        from dataclasses import asdict

        return asdict(obj)
    return str(obj)


def write_status(
    *,
    out_dir: Path,
    run_id: str,
    status: str,
    error: str | None,
    judge_model: str | None,
    tenant_id: str | None,
    progress: Mapping[str, Any] | None = None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    dataset_fingerprint: str | None = None,
    query_variant: str | None = None,
    endpoints: Sequence[str] | None = None,
) -> None:
    """写 ``status.json``——**原子替换**，因为它是别人正在读的唯一事实。"""

    out_dir.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "run_id": run_id,
        "status": status,
        "error": error,
        "judge_model": judge_model,
        "tenant_id": tenant_id,
    }
    if progress is not None:
        payload["progress"] = dict(progress)
    if dataset_id:
        payload["dataset_id"] = dataset_id
    if dataset_version:
        payload["dataset_version"] = dataset_version
    if dataset_fingerprint:
        payload["dataset_fingerprint"] = dataset_fingerprint
    if query_variant:
        payload["query_variant"] = query_variant
    if endpoints:
        payload["endpoints"] = list(endpoints)

    target = out_dir / "status.json"
    temporary = out_dir / ".status.json.tmp"
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )
    os.replace(temporary, target)


def write_run(
    *,
    out_dir: Path,
    run_id: str,
    judge_model: str,
    summary: Mapping[str, Any],
    results: Sequence[CaseResult],
    status: str,
    error: str | None = None,
    tenant_id: str | None = None,
    progress: Mapping[str, Any] | None = None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    dataset_fingerprint: str | None = None,
    query_variant: str | None = None,
    endpoints: Sequence[str] | None = None,
    endpoints_detail: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    """把一次 RAGAS 语义评测落成三个文件：报告、机读结果、状态。"""

    out_dir.mkdir(parents=True, exist_ok=True)
    report_tmp = out_dir / ".report.md.tmp"
    report_tmp.write_text(
        build_report(
            run_id=run_id,
            judge_model=judge_model,
            summary=summary,
            results=results,
            endpoints_detail=endpoints_detail,
        ),
        encoding="utf-8",
    )
    os.replace(report_tmp, out_dir / "report.md")
    results_payload: dict[str, Any] = {
        "run_id": run_id,
        "judge_model": judge_model,
        "summary": dict(summary),
        "cases": [item.__dict__ for item in results],
    }
    if dataset_id:
        results_payload["dataset_id"] = dataset_id
    if dataset_version:
        results_payload["dataset_version"] = dataset_version
    if dataset_fingerprint:
        results_payload["dataset_fingerprint"] = dataset_fingerprint
    if query_variant:
        results_payload["query_variant"] = query_variant
    if endpoints:
        results_payload["endpoints"] = list(endpoints)
    if endpoints_detail is not None:
        results_payload["endpoints_detail"] = [dict(entry) for entry in endpoints_detail]
    results_tmp = out_dir / ".results.json.tmp"
    results_tmp.write_text(
        json.dumps(results_payload, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )
    os.replace(results_tmp, out_dir / "results.json")
    write_status(
        out_dir=out_dir,
        run_id=run_id,
        status=status,
        error=error,
        judge_model=judge_model,
        tenant_id=tenant_id,
        progress=progress,
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        dataset_fingerprint=dataset_fingerprint,
        query_variant=query_variant,
        endpoints=endpoints,
    )


async def run_side_evidence(
    *,
    cases: Sequence[Mapping[str, Any]],
    judge: Judge,
    retrieve: Callable[[str], Awaitable[Sequence[str]]],
    out_dir: Path,
    run_id: str,
    limit: int | None = None,
    tenant_id: str | None = None,
    concurrency: int = 1,
    reference_generator: Callable[[str, Sequence[str]], Awaitable[str]] | None = None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    dataset_fingerprint: str | None = None,
    query_variant: str | None = None,
) -> dict[str, Any]:
    """跑一遍 RAGAS 四维语义评测并落盘；返回汇总。**异步 + 有界并发**。"""

    selected = list(cases)[:limit] if limit else list(cases)
    total = len(selected)
    slots = max(1, concurrency)
    semaphore = asyncio.Semaphore(slots)
    done = 0

    def _progress() -> None:
        write_status(
            out_dir=out_dir,
            run_id=run_id,
            status="running",
            error=None,
            judge_model=judge.model,
            tenant_id=tenant_id,
            progress={"done": done, "total": total},
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            dataset_fingerprint=dataset_fingerprint,
            query_variant=query_variant,
        )

    _progress()

    gen_fn = reference_generator or getattr(judge, "generate_reference_answer", None)
    faith_fn = getattr(judge, "faithfulness", None)
    rel_fn = getattr(judge, "answer_relevancy", None)

    async def _one(index: int, case: Mapping[str, Any]) -> CaseResult:
        nonlocal done
        question = str(case.get("question") or case.get("query") or "")
        reference = str(case.get("reference") or case.get("answer") or "")
        try:
            async with semaphore:
                contexts = list(await retrieve(question))
                cp = await judge.context_precision(
                    question=question, contexts=contexts, reference=reference
                )
                cr = await judge.context_recall(
                    question=question, contexts=contexts, reference=reference
                )
                response_text = ""
                faith_score: float | None = None
                rel_score: float | None = None
                partial_errors: list[str] = []
                if callable(gen_fn):
                    try:
                        response_text = str(await gen_fn(question, contexts) or "")
                    except Exception as sub_exc:  # noqa: BLE001
                        partial_errors.append(f"ref_gen: {type(sub_exc).__name__}: {sub_exc}")
                if response_text and callable(faith_fn):
                    try:
                        faith_score = await faith_fn(
                            question=question, contexts=contexts, response=response_text
                        )
                    except Exception as sub_exc:  # noqa: BLE001
                        partial_errors.append(f"faithfulness: {type(sub_exc).__name__}: {sub_exc}")
                if response_text and callable(rel_fn):
                    try:
                        rel_score = await rel_fn(question=question, response=response_text)
                    except Exception as sub_exc:  # noqa: BLE001
                        partial_errors.append(
                            f"answer_relevancy: {type(sub_exc).__name__}: {sub_exc}"
                        )
            return CaseResult(
                id=str(case.get("id") or ""),
                type=str(case.get("type") or "unknown"),
                question=question,
                cp=cp,
                cr=cr,
                faithfulness=faith_score,
                answer_relevancy=rel_score,
                response=response_text,
                reference=reference,
                error="; ".join(partial_errors) if partial_errors else None,
            )
        except Exception as exc:  # noqa: BLE001 - 单题失败不该炸掉整轮，但必须留痕
            return CaseResult(
                id=str(case.get("id") or ""),
                type=str(case.get("type") or "unknown"),
                question=question,
                cp=None,
                cr=None,
                faithfulness=None,
                answer_relevancy=None,
                reference=reference,
                error=f"{type(exc).__name__}: {exc}",
            )
        finally:
            done += 1
            _progress()

    results = list(await asyncio.gather(*(_one(i, c) for i, c in enumerate(selected))))

    summary = aggregate(results)
    scored = int(summary.get("scored") or 0)
    unscored = int(summary.get("unscored") or 0)
    if scored == 0:
        status = "failed"
        error = diagnose_all_unscored([r.error for r in results if r.error])
    elif unscored > 0:
        status = "partial"
        error = f"{unscored} 道题没评上（裁判配额 / 超时 / 限流），已从平均里排除"
    else:
        status = "ok"
        error = None
    write_run(
        out_dir=out_dir,
        run_id=run_id,
        judge_model=judge.model,
        summary=summary,
        results=results,
        status=status,
        error=error,
        tenant_id=tenant_id,
        progress={"done": total, "total": total},
        dataset_id=dataset_id,
        dataset_version=dataset_version,
        dataset_fingerprint=dataset_fingerprint,
        query_variant=query_variant,
    )
    return {"summary": summary, "status": status, "error": error}


async def run_multi_endpoint_side_evidence(
    *,
    cases: Sequence[Mapping[str, Any]],
    judge: Judge,
    retrievers: Mapping[str, Callable[[str], Awaitable[Sequence[str] | RetrievalBundle]]],
    endpoints: Sequence[str],
    out_dir: Path | None = None,
    run_id: str,
    limit: int | None = None,
    tenant_id: str | None = None,
    concurrency: int = 1,
    metrics_parallel: bool = True,
    reference_generator: Callable[[str, Sequence[str]], Awaitable[str]] | None = None,
    dataset_id: str | None = None,
    dataset_version: str | None = None,
    dataset_fingerprint: str | None = None,
    on_progress: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    on_complete: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """按选定的多个数据面接口（retrieve/rewrite/decompose/research）逐接口跑四维 RAGAS 语义评测。

    所有接口共享同一份题库与同一把裁判尺子；结果同时写入 ``endpoints_detail``（供多接口横向对比
    图表与逐题切换）和顶层 ``summary`` / ``cases``（默认取最后一个高阶接口，向后兼容旧列表视图）。
    """

    ordered_endpoints = normalize_ragas_endpoints(endpoints)
    selected = list(cases)[:limit] if limit else list(cases)
    total = len(selected) * len(ordered_endpoints)
    slots = max(1, concurrency)
    done = 0
    current_endpoint = ordered_endpoints[0]
    query_variant = (
        "direct"
        if ordered_endpoints == ["retrieve"]
        else ("rewrite" if ordered_endpoints == ["rewrite"] else ",".join(ordered_endpoints))
    )

    endpoints_detail: list[dict[str, Any]] = []
    all_results: list[CaseResult] = []
    last_results: list[CaseResult] = []
    last_summary: dict[str, Any] = {}
    flush_lock = asyncio.Lock()

    def _write_progress_sync(
        live_endpoints_detail: list[dict[str, Any]] | None = None,
        live_cases: list[CaseResult] | None = None,
        live_summary: dict[str, Any] | None = None,
    ) -> None:
        if out_dir is None:
            return
        if live_endpoints_detail:
            out_dir.mkdir(parents=True, exist_ok=True)
            partial_payload: dict[str, Any] = {
                "run_id": run_id,
                "judge_model": judge.model,
                "summary": dict(live_summary or {}),
                "cases": [item.__dict__ for item in (live_cases or [])],
                "endpoints": list(ordered_endpoints),
                "endpoints_detail": live_endpoints_detail,
            }
            if dataset_id:
                partial_payload["dataset_id"] = dataset_id
            if dataset_version:
                partial_payload["dataset_version"] = dataset_version
            if dataset_fingerprint:
                partial_payload["dataset_fingerprint"] = dataset_fingerprint
            if query_variant:
                partial_payload["query_variant"] = query_variant
            tmp_res = out_dir / ".results.json.tmp"
            tmp_res.write_text(
                json.dumps(partial_payload, ensure_ascii=False, indent=2, default=_json_default),
                encoding="utf-8",
            )
            os.replace(tmp_res, out_dir / "results.json")
        write_status(
            out_dir=out_dir,
            run_id=run_id,
            status="running",
            error=None,
            judge_model=judge.model,
            tenant_id=tenant_id,
            progress={"done": done, "total": total, "current_endpoint": current_endpoint},
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            dataset_fingerprint=dataset_fingerprint,
            query_variant=query_variant,
            endpoints=ordered_endpoints,
        )

    async def _flush_progress(
        ep_slots: Sequence[CaseResult | None] | None = None,
        *,
        completed_item: tuple[str, int, CaseResult] | None = None,
    ) -> None:
        async with flush_lock:
            live_detail: list[dict[str, Any]] = [dict(entry) for entry in endpoints_detail]
            live_cases_list: list[CaseResult] = list(last_results)
            live_summary_dict: dict[str, Any] = dict(last_summary)
            if ep_slots is not None:
                completed_cur = [item for item in ep_slots if item is not None]
                if completed_cur:
                    cur_summary = aggregate(completed_cur)
                    live_detail.append(
                        {
                            "endpoint": current_endpoint,
                            "summary": cur_summary,
                            "cases": [item.__dict__ for item in completed_cur],
                        }
                    )
                    live_cases_list = completed_cur
                    live_summary_dict = cur_summary
            if out_dir is not None:
                await asyncio.to_thread(
                    _write_progress_sync,
                    live_detail if live_detail else None,
                    live_cases_list if live_detail else None,
                    live_summary_dict if live_detail else None,
                )
            if on_progress is not None:
                ep_summaries = [
                    {
                        "endpoint": entry["endpoint"],
                        "summary": dict(entry.get("summary") or {}),
                        "case_count": len(entry.get("cases") or []),
                    }
                    for entry in live_detail
                ]
                await on_progress(
                    {
                        "run_id": run_id,
                        "status": "running",
                        "judge_model": judge.model,
                        "progress": {
                            "done": done,
                            "total": total,
                            "current_endpoint": current_endpoint,
                        },
                        "summary": live_summary_dict if live_detail else None,
                        "endpoints": list(ordered_endpoints),
                        "endpoints_summary": ep_summaries,
                        "query_variant": query_variant,
                        "completed_case": (
                            (completed_item[0], completed_item[1], dict(completed_item[2].__dict__))
                            if completed_item is not None
                            else None
                        ),
                    }
                )

    await _flush_progress()

    gen_fn = reference_generator or getattr(judge, "generate_reference_answer", None)
    cp_detail_fn = getattr(judge, "context_precision_detailed", None)
    cr_detail_fn = getattr(judge, "context_recall_detailed", None)
    faith_detail_fn = getattr(judge, "faithfulness_detailed", None)
    rel_detail_fn = getattr(judge, "answer_relevancy_detailed", None)
    faith_fn = getattr(judge, "faithfulness", None)
    rel_fn = getattr(judge, "answer_relevancy", None)

    async def _eval_cp(
        question: str, contexts: list[str], reference: str
    ) -> tuple[float | None, Any]:
        if callable(cp_detail_fn):
            return await cp_detail_fn(question=question, contexts=contexts, reference=reference)
        return (
            await judge.context_precision(
                question=question, contexts=contexts, reference=reference
            ),
            None,
        )

    async def _eval_cr(
        question: str, contexts: list[str], reference: str
    ) -> tuple[float | None, Any]:
        if callable(cr_detail_fn):
            return await cr_detail_fn(question=question, contexts=contexts, reference=reference)
        return (
            await judge.context_recall(question=question, contexts=contexts, reference=reference),
            None,
        )

    async def _eval_faith(
        question: str, contexts: list[str], response_text: str
    ) -> tuple[float | None, Any]:
        if callable(faith_detail_fn):
            return await faith_detail_fn(
                question=question, contexts=contexts, response=response_text
            )
        if callable(faith_fn):
            return (
                await faith_fn(question=question, contexts=contexts, response=response_text),
                None,
            )
        return None, None

    async def _eval_rel(question: str, response_text: str) -> tuple[float | None, Any]:
        if callable(rel_detail_fn):
            return await rel_detail_fn(question=question, response=response_text)
        if callable(rel_fn):
            return await rel_fn(question=question, response=response_text), None
        return None, None

    for ep in ordered_endpoints:
        current_endpoint = ep
        ep_slots: list[CaseResult | None] = [None] * len(selected)
        await _flush_progress(ep_slots)
        retrieve_fn = retrievers[ep]
        semaphore = asyncio.Semaphore(slots)

        async def _score_one(
            idx: int,
            case: Mapping[str, Any],
            _retrieve: Callable[[str], Awaitable[Sequence[str] | RetrievalBundle]] = retrieve_fn,
            _sem: asyncio.Semaphore = semaphore,
            _slots: list[CaseResult | None] = ep_slots,
        ) -> CaseResult:
            nonlocal done
            question = str(case.get("question") or case.get("query") or "")
            reference = str(case.get("reference") or case.get("answer") or "")
            retrieval_trace: dict[str, Any] | None = None
            retrieved_chunks: list[dict[str, Any]] | None = None
            judge_details: dict[str, Any] = {}
            outcome_case: CaseResult | None = None
            try:
                async with _sem:
                    try:
                        raw_ret = await _retrieve(question)
                        if isinstance(raw_ret, RetrievalBundle):
                            contexts = list(raw_ret.contexts)
                            retrieval_trace = raw_ret.trace
                            retrieved_chunks = raw_ret.chunks
                        else:
                            contexts = list(raw_ret)
                    except Exception as ret_exc:  # noqa: BLE001
                        outcome_case = CaseResult(
                            id=str(case.get("id") or ""),
                            type=str(case.get("type") or "unknown"),
                            question=question,
                            cp=None,
                            cr=None,
                            faithfulness=None,
                            answer_relevancy=None,
                            reference=reference,
                            error=_format_case_error(ret_exc, stage="retrieval"),
                        )
                        return outcome_case

                    cp: float | None = None
                    cr: float | None = None
                    response_text = ""
                    faith_score: float | None = None
                    rel_score: float | None = None
                    partial_errors: list[str] = []

                    # 波次 1：CP + CR + 参考回答生成彼此独立，开启并行可缩短 50%~60% 单题延迟
                    if metrics_parallel:

                        async def _safe_gen() -> str:
                            if not callable(gen_fn):
                                return ""
                            return str(await gen_fn(question, contexts) or "")

                        w1 = await asyncio.gather(
                            _eval_cp(question, contexts, reference),
                            _eval_cr(question, contexts, reference),
                            _safe_gen(),
                            return_exceptions=True,
                        )
                        cp_res, cr_res, gen_res = w1
                        if isinstance(cp_res, BaseException) and isinstance(cr_res, BaseException):
                            raise cp_res
                        if isinstance(cp_res, BaseException):
                            partial_errors.append(
                                f"context_precision: {type(cp_res).__name__}: {cp_res}"
                            )
                        else:
                            cp, cp_det = cp_res
                            if cp_det is not None:
                                judge_details["context_precision"] = cp_det
                        if isinstance(cr_res, BaseException):
                            partial_errors.append(
                                f"context_recall: {type(cr_res).__name__}: {cr_res}"
                            )
                        else:
                            cr, cr_det = cr_res
                            if cr_det is not None:
                                judge_details["context_recall"] = cr_det
                        if isinstance(gen_res, BaseException):
                            partial_errors.append(f"ref_gen: {type(gen_res).__name__}: {gen_res}")
                        else:
                            response_text = gen_res

                        # 波次 2：Faithfulness + AnswerRelevancy 彼此独立，并行评判
                        if response_text and (
                            callable(faith_detail_fn)
                            or callable(faith_fn)
                            or callable(rel_detail_fn)
                            or callable(rel_fn)
                        ):
                            w2 = await asyncio.gather(
                                _eval_faith(question, contexts, response_text),
                                _eval_rel(question, response_text),
                                return_exceptions=True,
                            )
                            faith_res, rel_res = w2
                            if isinstance(faith_res, BaseException):
                                partial_errors.append(
                                    f"faithfulness: {type(faith_res).__name__}: {faith_res}"
                                )
                            else:
                                faith_score, faith_det = faith_res
                                if faith_det is not None:
                                    judge_details["faithfulness"] = faith_det
                            if isinstance(rel_res, BaseException):
                                partial_errors.append(
                                    f"answer_relevancy: {type(rel_res).__name__}: {rel_res}"
                                )
                            else:
                                rel_score, rel_det = rel_res
                                if rel_det is not None:
                                    judge_details["answer_relevancy"] = rel_det
                    else:
                        cp, cp_det = await _eval_cp(question, contexts, reference)
                        if cp_det is not None:
                            judge_details["context_precision"] = cp_det
                        cr, cr_det = await _eval_cr(question, contexts, reference)
                        if cr_det is not None:
                            judge_details["context_recall"] = cr_det
                        if callable(gen_fn):
                            try:
                                response_text = str(await gen_fn(question, contexts) or "")
                            except Exception as sub_exc:  # noqa: BLE001
                                partial_errors.append(
                                    f"ref_gen: {type(sub_exc).__name__}: {sub_exc}"
                                )
                        if response_text and (callable(faith_detail_fn) or callable(faith_fn)):
                            try:
                                faith_score, faith_det = await _eval_faith(
                                    question, contexts, response_text
                                )
                                if faith_det is not None:
                                    judge_details["faithfulness"] = faith_det
                            except Exception as sub_exc:  # noqa: BLE001
                                partial_errors.append(
                                    f"faithfulness: {type(sub_exc).__name__}: {sub_exc}"
                                )
                        if response_text and (callable(rel_detail_fn) or callable(rel_fn)):
                            try:
                                rel_score, rel_det = await _eval_rel(question, response_text)
                                if rel_det is not None:
                                    judge_details["answer_relevancy"] = rel_det
                            except Exception as sub_exc:  # noqa: BLE001
                                partial_errors.append(
                                    f"answer_relevancy: {type(sub_exc).__name__}: {sub_exc}"
                                )
                outcome_case = CaseResult(
                    id=str(case.get("id") or ""),
                    type=str(case.get("type") or "unknown"),
                    question=question,
                    cp=cp,
                    cr=cr,
                    faithfulness=faith_score,
                    answer_relevancy=rel_score,
                    response=response_text,
                    reference=reference,
                    error="; ".join(partial_errors) if partial_errors else None,
                    retrieval_trace=retrieval_trace,
                    retrieved_chunks=retrieved_chunks,
                    judge_details=judge_details or None,
                )
                return outcome_case
            except Exception as exc:  # noqa: BLE001
                outcome_case = CaseResult(
                    id=str(case.get("id") or ""),
                    type=str(case.get("type") or "unknown"),
                    question=question,
                    cp=None,
                    cr=None,
                    faithfulness=None,
                    answer_relevancy=None,
                    reference=reference,
                    error=_format_case_error(exc, stage="judge"),
                    retrieval_trace=retrieval_trace,
                    retrieved_chunks=retrieved_chunks,
                )
                return outcome_case
            finally:
                if outcome_case is not None:
                    _slots[idx] = outcome_case
                done += 1
                await _flush_progress(
                    _slots,
                    completed_item=(ep, idx, outcome_case) if outcome_case is not None else None,
                )

        ep_results = list(await asyncio.gather(*(_score_one(i, c) for i, c in enumerate(selected))))
        ep_summary = aggregate(ep_results)
        endpoints_detail.append(
            {
                "endpoint": ep,
                "summary": ep_summary,
                "cases": [item.__dict__ for item in ep_results],
            }
        )
        all_results.extend(ep_results)
        last_results = ep_results
        last_summary = ep_summary

    total_scored = sum(1 for item in all_results if item.scored)
    total_unscored = sum(1 for item in all_results if not item.scored)
    if total_scored == 0:
        status = "failed"
        error = diagnose_all_unscored([r.error for r in all_results if r.error])
    elif total_unscored > 0:
        status = "partial"
        unscored_items = [item for item in all_results if not item.scored]
        ret_errs = sum(1 for item in unscored_items if (item.error or "").startswith("[retrieval]"))
        judge_errs = total_unscored - ret_errs
        parts: list[str] = []
        if ret_errs > 0:
            parts.append(f"{ret_errs} 条检索/改写异常")
        if judge_errs > 0:
            parts.append(f"{judge_errs} 条裁判未评上")
        detail_msg = "、".join(parts) if parts else f"{total_unscored} 条评测记录未评上"
        error = f"{detail_msg}，已从平均里排除（逐题原因见题目明细）"
    else:
        status = "ok"
        error = None

    report_markdown = build_report(
        run_id=run_id,
        judge_model=judge.model,
        summary=last_summary,
        results=last_results,
        endpoints_detail=endpoints_detail,
    )
    final_progress = {"done": total, "total": total, "current_endpoint": ordered_endpoints[-1]}
    final_ep_summaries = [
        {
            "endpoint": entry["endpoint"],
            "summary": dict(entry.get("summary") or {}),
            "case_count": len(entry.get("cases") or []),
        }
        for entry in endpoints_detail
    ]
    if out_dir is not None:
        await asyncio.to_thread(
            write_run,
            out_dir=out_dir,
            run_id=run_id,
            judge_model=judge.model,
            summary=last_summary,
            results=last_results,
            status=status,
            error=error,
            tenant_id=tenant_id,
            progress=final_progress,
            dataset_id=dataset_id,
            dataset_version=dataset_version,
            dataset_fingerprint=dataset_fingerprint,
            query_variant=query_variant,
            endpoints=ordered_endpoints,
            endpoints_detail=endpoints_detail,
        )
    if on_complete is not None:
        await on_complete(
            {
                "run_id": run_id,
                "status": status,
                "error": error,
                "judge_model": judge.model,
                "progress": final_progress,
                "summary": last_summary,
                "endpoints": list(ordered_endpoints),
                "endpoints_summary": final_ep_summaries,
                "query_variant": query_variant,
                "report_markdown": report_markdown,
            }
        )
    return {
        "summary": last_summary,
        "endpoints": ordered_endpoints,
        "endpoints_detail": endpoints_detail,
        "endpoints_summary": final_ep_summaries,
        "report_markdown": report_markdown,
        "status": status,
        "error": error,
    }


__all__ = [
    "CaseResult",
    "Judge",
    "RAGAS_ENDPOINTS",
    "RAGAS_ENDPOINT_LABELS",
    "RetrievalBundle",
    "SIDE_EVIDENCE_CASE_COUNT",
    "aggregate",
    "build_report",
    "normalize_ragas_endpoints",
    "run_multi_endpoint_side_evidence",
    "run_side_evidence",
    "write_run",
]
