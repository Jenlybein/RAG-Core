"""受控 Research 提示词构造与优先级配额材料渲染器。

本模块只做字符串拼装，零 IO、零模型调用、零框架依赖：
* 规划提示词绝不接收检索材料（基准在问题侧，不在材料侧，ADR-0029 决策三）；
* 覆盖判定提示词按「最新补证轮新材料 > 已确认支撑核心证据 > 其余候选」优先级配额渲染
  22,000 字窗口，截断只影响提示词，绝不截断交付材料池。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.services.research.state import (
    SUPPORT_NONE,
    SUPPORT_SUPPORTED,
    PlanPoint,
    PointVerdict,
)
from app.services.research_limits import (
    MAX_FIRST_ROUND_QUERIES,
    MAX_FOLLOWUP_QUERIES,
    MAX_FOLLOWUP_ROUNDS,
    MAX_MODEL_CALLS,
    MAX_POINTS,
    STAGE_BUDGET_SECONDS,
    ResearchLimits,
)
from app.services.runtime_settings import (
    research_decider_max_item_chars,
    research_decider_max_material_chars,
)


def _planner_system(limits: ResearchLimits) -> str:
    return (
        "你在为一次知识库受控研究做检索规划。给定用户的问题（以及可选的知识库范围语境）：\n"
        "1. 先判**意图（intent）**：如果这句话里没有任何想查的东西（只有标点、符号、感叹词、"
        "复读字符或纯情绪发泄而无具体信息需求），把 intent 设为 no_content、reason 用一句话说明，"
        "points 与 queries 留空，到此为止；只要问到了任何具体的事，intent 设为 search。\n"
        "2. 判定**路由（route）**（先判是否可走 direct 快路径，绝不对单主题问题过度拆解）：\n"
        "   - direct：**优先适用**。只要问题聚焦单一主体、单一故障现象、单一错误码、单一条款/规则，"
        "或在同一文档章节内即可一次查全（即使原句带有口语、背景铺垫、多个限定条件，或同时追问同一条目的两个属性，"
        "如「某网关橙灯慢闪对应什么故障码和接线原因」「标准化网关退货天数与折旧费规定」），"
        "一律设 route=direct、仅列 **1 个**要点，并在 rewritten_query 中提炼 1 条 10~25 字去噪规范检索句（queries 仅给 1 条）。\n"
        "   - parallel：仅当涉及**多个独立实体对比**或**跨多篇独立文档/主题域**时使用，"
        "拆成 2~{max_first_round_queries} 个无依赖根要点（depends_on=[]），不要把同一章节里的细碎属性强拆成多条查询。\n"
        "   - multihop：存在先后桥接依赖的串行多跳问题（后续要点必须依赖前置要点查出的实体、批次、错误码、版本或决议号），"
        "用 depends_on 标注前置要点序号（1-based，如 [1]）。\n"
        "3. 列出回答问题所需的原子要点（points），每个要点一句不超过 30 字的中文，"
        f"最多 {limits.max_points} 个；对 parallel / multihop 复合问题**不要漏列独立子主题或缺失维度**——要点漏了，缺口就不会出现。\n"
        "4. 为**每个无依赖根要点**（depends_on=[]）各给一条可直接检索的陈述句查询（queries），"
        f"绑定对应要点序号（从 1 起）；**queries 数量严格不超过 {limits.max_first_round_queries} 条**。"
        "下游依赖要点不在首轮盲搜，留待上游事实查明后由补证阶段桥接检索。\n"
        "要求：只做检索规划，不生成答案正文，不输出切片 id 或文档 id；查询完全自包含，不使用「它/其/前者/后者」等指代词。"
    ).replace("{max_first_round_queries}", str(limits.max_first_round_queries))


def _judge_system(limits: ResearchLimits) -> str:
    return (
        "你在担任受控研究的覆盖判定与多跳桥接控制器。**「支撑」的定义：材料里能直接读出该事实**，"
        "不是「主题相关」——相关但读不出结论的材料不算支撑。\n"
        "给定问题、带依赖关系的要点清单（A1 起）、已知上游桥接事实（若有）以及已检索到的材料（带真实池序号）：\n"
        "1. 对**每一个要点**各给一条判定：status=supported 并列出能直接读出该事实的材料序号，"
        "同时用一句话提炼 concise 的 extracted_fact（供下游依赖要点使用的实体名、错误码、版本、规则名或关键数值）；"
        f"或 status={SUPPORT_NONE}（材料里没有能直接读出它的事实，materials 留空，extracted_fact 为 null）"
        f"——没有支撑时必须写 {SUPPORT_NONE}，绝不把「主题相关」算成 supported。\n"
        f"2. 对 status 为 {SUPPORT_NONE} 的要点，生成**严格不超过 {limits.max_followup_queries} 条**定向补证查询"
        "（每条含 point、query、reason）：\n"
        "   - 若该要点是**已解锁的下游依赖要点**（其 depends_on 均已 supported），**必须**结合上游 "
        "extracted_fact 构造精确查询，reason 填 bridge_hop；\n"
        "   - 若为无依赖要点或换词补搜，reason 填 rephrase；若判断库中大概率无该信息，reason 填 absent_likely。\n"
        "要求：每个要点都必须有一条判定，一个都不许漏；只输出要点序号、状态、材料序号、extracted_fact 与查询文本；"
        "不要输出材料正文，不要输出切片 id，不要生成最终答案。"
    )


_DEFAULT_PROMPT_LIMITS = ResearchLimits(
    max_points=MAX_POINTS,
    max_first_round_queries=MAX_FIRST_ROUND_QUERIES,
    max_followup_rounds=MAX_FOLLOWUP_ROUNDS,
    max_followup_queries=MAX_FOLLOWUP_QUERIES,
    max_model_calls=MAX_MODEL_CALLS,
    stage_budget_seconds=STAGE_BUDGET_SECONDS,
)

_PLANNER_SYSTEM = _planner_system(_DEFAULT_PROMPT_LIMITS)
_JUDGE_SYSTEM = _judge_system(_DEFAULT_PROMPT_LIMITS)


def build_planner_prompt(*, query: str, kb_context: str | None = None) -> str:
    """规划阶段的用户消息：原问题 + 可选的中性知识库范围语境（绝不含任何检索材料）。

    不给它任何材料是刻意的：规划发生在检索之前，此时手里没有任何材料；``kb_context`` 仅含
    知识库名称与描述（与 Stage 5/6 同源），帮助消歧通用术语而不引入任何语料正文。
    """

    cleaned = kb_context.strip() if isinstance(kb_context, str) else ""
    if cleaned:
        return f"问题：{query}\n知识库范围：{cleaned}"
    return f"问题：{query}"


def build_judge_prompt(
    *,
    query: str,
    points: Sequence[PlanPoint],
    materials: Sequence[Mapping[str, Any]],
    prior_verdicts: Sequence[PointVerdict] = (),
    latest_round_indices: Sequence[int] = (),
    supported_indices: Sequence[int] = (),
) -> str:
    """覆盖判定的用户消息：问题 + 依赖要点清单 + 已知桥接事实 + 优先级配额渲染的材料（带真实池序号）。

    材料带真实 1-based 池序号而不带 id：模型能表达的只有「第几条撑住了第几个要点」。正文按
    :data:`MAX_DECIDER_MATERIAL_CHARS` 优先级配额截断：最新补证轮材料 > 已确认支撑核心证据 >
    其余候选，截断只影响提示词，不影响交回给调用方的完整材料（「成本可以截断，材料不许截断」）。
    """

    point_lines = "\n".join(
        f"{point.point_id}. {point.text}"
        + (f" [依赖: {', '.join(point.depends_on)}]" if point.depends_on else "")
        for point in points
    )
    sections = [
        f"问题：{query}",
        f"要点清单：\n{point_lines}",
    ]
    bridge_facts = [
        f"- {verdict.point_id}：{verdict.extracted_fact}"
        for verdict in prior_verdicts
        if verdict.status == SUPPORT_SUPPORTED and verdict.extracted_fact
    ]
    if bridge_facts:
        sections.append("已知上游桥接事实：\n" + "\n".join(bridge_facts))
    rendered = _render_materials(
        materials,
        latest_round_indices=latest_round_indices,
        supported_indices=supported_indices,
    )
    sections.append(f"已检索到的材料（共 {len(materials)} 条，序号即真实池序号）：\n{rendered}")
    return "\n\n".join(sections)


def _render_materials(
    materials: Sequence[Mapping[str, Any]],
    *,
    latest_round_indices: Sequence[int] = (),
    supported_indices: Sequence[int] = (),
) -> str:
    """优先级配额渲染器：最新补证轮新材料 > 已确认支撑证据 > 其余候选；每条保留真实 1-based 池序号。

    截断只影响**提示词**，不影响交回给调用方的材料（``materials`` 里的正文逐字完整）：
    「成本可以截断，材料不许截断」。
    """

    total_count = len(materials)
    if total_count == 0:
        return ""

    seen: set[int] = set()
    p1: list[int] = []
    for idx in latest_round_indices:
        if 1 <= idx <= total_count and idx not in seen:
            seen.add(idx)
            p1.append(idx)

    p2: list[int] = []
    for idx in supported_indices:
        if 1 <= idx <= total_count and idx not in seen:
            seen.add(idx)
            p2.append(idx)

    p3: list[int] = [idx for idx in range(1, total_count + 1) if idx not in seen]

    ordered: list[tuple[int, int]] = (
        [(idx, 1) for idx in p1] + [(idx, 2) for idx in p2] + [(idx, 3) for idx in p3]
    )
    total_chars = sum(len(str(row.get("content") or "")) for row in materials)
    p1_chars = sum(len(str(materials[idx - 1].get("content") or "")) for idx in p1)
    max_material_chars = research_decider_max_material_chars()
    max_item_chars = research_decider_max_item_chars()
    budget = max_material_chars

    lines: list[str] = []
    for index, priority in ordered:
        if budget <= 0:
            break
        row = materials[index - 1]
        content = str(row.get("content") or "")
        if total_chars <= max_material_chars:
            item_limit = budget
        elif priority == 1:
            if p1_chars <= max_material_chars:
                item_limit = budget
            else:
                item_limit = min(budget, max(1000, max_material_chars // max(1, len(p1))))
        else:
            item_limit = min(budget, max_item_chars)
        excerpt = content[:item_limit]
        budget -= len(excerpt)
        heading = str(row.get("heading_path") or "")
        title = str(row.get("title") or "")
        lines.append(f"{index}. 《{title}》{f' · {heading}' if heading else ''}\n{excerpt}")
    return "\n\n".join(lines)
