"""依赖约束自洽性守卫：不碰外部服务也能发现「装得上、跑不通」的组合。

本文件只读 `importlib.metadata` 的 Requires-Dist 元数据，把「上游声明的可选依赖窗口」
与「实际装到的版本」对齐，不发任何网络请求。
"""

from __future__ import annotations

import importlib.metadata as metadata

from packaging.requirements import Requirement
from packaging.version import Version


def _declared_requirements(distribution: str) -> list[Requirement]:
    """读一个已安装分发的 Requires-Dist；没有元数据时返回空列表。"""

    return [Requirement(raw) for raw in (metadata.requires(distribution) or [])]


def _requirements_for(
    distribution: str, dependency: str, *, extra: str | None
) -> list[Requirement]:
    """挑出某分发的某条依赖声明；`extra=None` 只取无条件声明。"""

    selected: list[Requirement] = []
    for requirement in _declared_requirements(distribution):
        if requirement.name.lower() != dependency.lower():
            continue
        if extra is None:
            if requirement.marker is None:
                selected.append(requirement)
            continue
        if requirement.marker is not None and requirement.marker.evaluate({"extra": extra}):
            selected.append(requirement)
    return selected


def _assert_satisfied(installed: str, requirements: list[Requirement], *, context: str) -> None:
    version = Version(metadata.version(installed))
    for requirement in requirements:
        assert version in requirement.specifier, (
            f"{context}: 已安装 {installed}=={version} 不满足约束 "
            f"{requirement}（这条在真实调用时才会炸，离线 CI 看不出来）"
        )


def test_hatchet_sdk_installed_and_celery_removed() -> None:
    """后台任务底座已彻底切换至 hatchet-sdk 2.x，Celery 与 Kombu 不再存在于依赖环境。"""

    installed = Version(metadata.version("hatchet-sdk"))
    assert installed.major == 2, f"hatchet-sdk 应锁定在 2.x，当前为 {installed}"
    assert Version(metadata.version("redis")) == Version("5.2.0")

    for removed in ("celery", "kombu"):
        try:
            found = metadata.version(removed)
        except metadata.PackageNotFoundError:
            found = None
        assert found is None, f"历史依赖 {removed}=={found} 不应继续安装"


# ── 第 4 步票 1：模型接入层带来的新链条 ──
#
# 与上面三条同源：这些约束在离线测试里一点症状都没有，却会在第一次真实调用时炸。
# langgraph 只在 langchain 1.x 的运行时被间接拉起，评测库 ragas 则把 langchain 与
# openai 同时钉在各自的窗口里——三条链各自自洽、合起来不一定能跑。


def test_installed_langchain_core_satisfies_langgraph_requirement() -> None:
    """langgraph 由 langchain 1.x 自带；它声明的 langchain-core 窗口必须覆盖实际装到的版本。"""

    requirements = _requirements_for("langgraph", "langchain-core", extra=None)
    assert requirements, "langgraph 没有声明 langchain-core 依赖，说明元数据异常"
    _assert_satisfied("langchain-core", requirements, context="langgraph -> langchain-core")


def test_installed_langchain_satisfies_langchain_openai_requirement() -> None:
    """三家适配器（openai / anthropic / google-genai）都要求各自的 langchain-core 窗口。"""

    for distribution in ("langchain-openai", "langchain-anthropic", "langchain-community"):
        requirements = _requirements_for(distribution, "langchain-core", extra=None)
        assert requirements, f"{distribution} 没有声明 langchain-core 依赖，说明元数据异常"
        _assert_satisfied(
            "langchain-core", requirements, context=f"{distribution} -> langchain-core"
        )


def test_installed_openai_satisfies_ragas_and_langchain_openai_requirements() -> None:
    """评测库与适配器对 openai 的窗口必须同时覆盖实际装到的 openai。"""

    for distribution in ("ragas", "langchain-openai"):
        requirements = _requirements_for(distribution, "openai", extra=None)
        assert requirements, f"{distribution} 没有声明 openai 依赖，说明元数据异常"
        _assert_satisfied("openai", requirements, context=f"{distribution} -> openai")


def test_langchain_community_keeps_ragas_importable() -> None:
    """ragas 0.4.3 在模块顶层 import `langchain_community.chat_models.vertexai`。

    该模块在 langchain-community 0.4.2 被删掉，装最新版会让 `import ragas` 直接
    ModuleNotFoundError——而评测代码要到第 7 步才会 import 它，中间这段时间没有任何
    离线测试会碰到。所以这里直接守「模块还在」这一事实，而不是守版本号。
    """

    from importlib.util import find_spec

    assert find_spec("langchain_community.chat_models.vertexai") is not None, (
        "langchain-community 太新：ragas 依赖的 chat_models.vertexai 已被删除，"
        "评测库会 import 失败（pyproject 里钉住 0.4.1 就是为这条）"
    )


# ── 票 100：观测 SDK 升 5.x，以及它顺带暴露的两处「无声失效」 ──
#
# 下面两条守的都不是版本号对不对，而是「上游换掉我们依赖的那点东西时，套件要先红」。
# 两处都没有运行时症状：一个是评测库的私有导入，一个是仓库里没有任何模块 import 的 SDK。


def test_ragas_id_based_metrics_are_importable() -> None:
    """评测报告的 context_precision / context_recall 靠 ragas 的两个 ID 版指标。

    为什么要守：`IDBasedContextPrecision` / `IDBasedContextRecall` 住在上划线开头的
    私有模块（`ragas.metrics._context_precision` / `_context_recall`）里，**不在
    `ragas.metrics.__all__`** 中；从 `ragas.metrics` 上直接取虽然还能拿到，但会触发
    DeprecationWarning，明确写着 v1.0 会删掉。0.4.3 里它建议的替代路径
    （`ragas.metrics.collections`）还没有导出这两个类，所以私有模块是目前唯一能用的入口。

    这两个指标是我们「拿检索返回的 chunk id 直接对标注」的唯一途径——不带 ID 的版本
    要再跑一次 LLM 判分，成本与口径都不同。真到 ragas 1.0 那天，评测脚本会 ImportError；
    可如果当期没人手动跑评测，报告只会变成一排空值，看起来像「检索退化了」。
    所以这里守导入本身：让套件当场红，而不是让报告悄悄变空。
    """

    from ragas.metrics._context_precision import IDBasedContextPrecision
    from ragas.metrics._context_recall import IDBasedContextRecall
    from ragas.metrics.base import Metric

    for metric_class in (IDBasedContextPrecision, IDBasedContextRecall):
        # 只断言「确实是我们认识的那个指标类」，不碰它的打分实现。
        assert issubclass(metric_class, Metric), (
            f"{metric_class.__name__} 不再是 ragas 的 Metric 子类：ragas 改了指标基类，"
            "评测脚本的用法要跟着改"
        )


def test_langfuse_stays_on_major_version_five() -> None:
    """观测 SDK 必须留在 5.x：这是唯一「降级了也没人会发现」的依赖。

    为什么要守大版本：langfuse 5.x 整体换成 OpenTelemetry 底座，trace / span 的取用
    口径与 2.x 是两套 API。而本仓库的观测层是**旁路**（见 docs/架构.md：所有打点包在
    try/except 里，异常只记日志、绝不外抛），当前也没有任何模块 import langfuse——
    意思是把它降回 2.x 既不会让任何测试变红，也不会让检索失败，只会在生产上让埋点
    静默失效。埋点是按 5.x 写的，所以这里把「大版本 5」钉进套件。
    """

    installed = Version(metadata.version("langfuse"))
    assert installed.major == 5, (
        f"已安装 langfuse=={installed}：埋点按 5.x 的 API 写，"
        "降回 2.x 不会有任何测试报错，只会让 trace 静默失效"
    )
