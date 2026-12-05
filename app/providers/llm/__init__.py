"""大模型能力出口：抽象 + 按「供应商 + 模型角色」装配的工厂。

换供应商只改环境变量（``LLM_PROVIDER`` 与该家的 key / 模型名），业务代码零改动；
一家都没配时返回空实现，离线环境照常启动（仓库的离线测试全都跑在这条路上）。

## 解析顺序（#94 起，顺序本身就是契约）

1. ``runtime_settings`` 的**角色指针**（``model.role.default``，词表只在 ``app/core/model_roles.py``）指向
   一条 ``model_configs`` 行 → 用那一行的 provider / base_url / model / api_key 装配；
2. 没有指针、或指针指向的行已经消失 → 回落 ``.env`` 的单供应商（改造前的行为）；
3. ``.env`` 也没配 key → 空实现（**离线与 CI 的行为必须逐字不变**，这是 #94 的回归红线）。

「指针指向的行不见了」只记一条 warning 并回落第 2 步，**不在请求路径上抛异常**：手工删
库、回滚失败的迁移都能造出这个状态，而一个正在服务的进程不该因为库里有半条脏数据就让
所有租户的检索 500（与配置中台「丢弃那一行、保留上一份好值」同一条纪律）。

## 解析器是**注入**的（组合根注入，#82 修复层向倒置）

第 1 步要读库，但本层**不许 import ``app.services``**：``app.providers`` 是依赖链的最内层，
``app.services`` 才是它的上层；反过来 import 会让「换一家供应商只改环境变量」这句话的
实现被业务层绑住，也会在 import 时把一整套服务层拖进任何只想要一个 Provider 的地方。

所以「角色 → 一条接入」是一条可注入的回调：:data:`RoleResolver`（``Callable[[str],
Awaitable[RoleEndpoint | None]]``），由 :func:`set_role_resolver` 写入。``get_llm_provider``
**只用**注入的解析器；没注入、或解析器返回 ``None`` → 回落第 2 步的 ``.env``（离线 / CI /
全新部署都落到这里，行为与改造前逐字一致）。解析器**不许抛**：读库失败应返回 ``None``
（回落 ``.env`` 是这条路径的既定行为，不是调用方的错误）。

**解析器与工厂都是协程**（票 #137）：角色指针只能在事件循环上走 ``AsyncSession`` 读，
而 ``get_llm_provider`` 是每次装配都要算一次指纹的入口——同步工厂会把那次读库压在循环上。
解析器的形状因此也是 ``async``：同步替身在 ``await`` 处当场坏掉，而不是被悄悄接受。

注入点在各运行进程的组合根：``app/main.py``（API 进程启动处）、``app/tasks/indexing.py``
与 ``app/tasks/eval_tasks.py``（Hatchet Worker 入口），以及 ``app/eval/cli.py``
（真实端到端评测 CLI 的 ``run-stage`` / ``run-ladder`` 子命令）。纯离线脚本与离线校验
子命令（如 ``validate``）不注入，即走「没有角色指针」的 ``.env`` / 空实现路径。

**重排没有独立的模型配置**：一期 ``RerankProvider`` 包着 ``LLMProvider``（ADR-0002），
它调的就是 ``get_llm_provider("fast")``。不要在这里加「重排模型」这一档——加了也没有
任何调用点会去读它，而面板上多一个下拉框，用户会以为改了生效。

## 为什么参数装配写在这里而不是散在调用点

``init_chat_model`` 的 provider 名、默认地址、key 落在哪个配置项，是一张「事实表」。
它只该有一份，否则换一家供应商就要改 N 处调用点，而这份表恰好就是「只改环境变量」
这句话的实现。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog

from app.core.config import settings
from app.core.http_clients import model_traffic_client_options
from app.core.llm_vendors import LLM_VENDORS

if TYPE_CHECKING:  # pragma: no cover —— 只给类型检查用，运行时不导入
    from langchain_core.language_models import BaseChatModel
from app.core.model_roles import (
    MODEL_DEFAULT,
    MODEL_ROLES,
    MODEL_SCENE_KEYS,
    SCENE_LOOKUP_PREFIX,
    is_valid_role_name,
)
from app.providers.langchain_runtime import apply_framework_telemetry_switches
from app.providers.llm.base import LLMProvider
from app.providers.llm.langchain_llm import LangChainLLMProvider
from app.providers.llm.noop import NoopLLMProvider
from app.providers.upstream_errors import infer_provider_name

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class RoleEndpoint:
    """Provider 层眼里的「一条模型接入」：装配所需的四个字段 + 一个给告警用的 id。

    刻意不复用服务层的 ``ModelConfigSpec``：那是 ``model_config_service`` 的数据形状。
    Provider 认识它会立刻把层向倒过来（``app.services`` 依赖 ``app.providers``，不是反过来），
    而这条倒置正是 #82 修掉的东西。``config_id`` 只进日志，不参与任何判定。
    """

    provider: str
    base_url: str
    model: str
    api_key: str
    config_id: str = ""


#: 「角色 → 它现在该用的那一条」的解析器签名。返回 ``None`` = 没有指向，调用方回落 ``.env``。
#:
#: 协程而不是普通函数（票 #137）：那次读库只能在事件循环上走 ``AsyncSession``，而这条
#: 回调是唯一读库的位置。同步替身在 ``await`` 处当场坏掉——替身不许比真货宽容。
RoleResolver = Callable[[str], Awaitable[RoleEndpoint | None]]

#: 进程级注入点；``None`` 表示未注入（只用 ``.env``）。唯一写入口是 :func:`set_role_resolver`。
_role_resolver: RoleResolver | None = None


def set_role_resolver(resolver: RoleResolver | None) -> None:
    """注入角色解析器（**组合根**的事，见模块文档）。

    ``None`` 是复位：测试与离线脚本用它确定性地回到「没有角色指针」的单供应商路径，
    不依赖「哪个模块先被 import」这种顺序。
    """

    global _role_resolver
    _role_resolver = resolver


async def _resolved_endpoint(role: str) -> RoleEndpoint | None:
    """当前注入的解析器给出的那一条；没注入就是 ``None``（等价于「库里没有指针」）。

    **必须 await**：解析器要读库（``AsyncSession``），这是本模块里唯一一次读库。
    """

    return None if _role_resolver is None else await _role_resolver(role)


@dataclass(frozen=True)
class _Vendor:
    """一家供应商的装配知识：规范供应商名、框架里的 provider 名、默认地址、key 落在哪个配置项。"""

    name: str
    chat_provider: str
    default_base_url: str
    key_setting: str


# 前三家（DeepSeek / 千问 / 豆包 Ark）都讲 OpenAI 兼容协议，只是地址与 key 不同——
# 这正是「换一家只改环境变量」能成立的现实基础。千问没有固定地址：工作空间 ID 嵌在
# URL 里（每个租户一份），只能由运维填 LLM_BASE_URL，这里给空串表示「必须自己填」。
#
# **这张表的键必须与 ``app.core.llm_vendors.LLM_VENDORS`` 逐个相等**：那份名单是
# ``LLM_PROVIDER`` 启动期校验的依据，这张表是装配知识。名单在 config 侧（那里要校验），
# 装配知识在工厂侧（那是 LangChain 的参数），两边都不复制对方的职责；对应关系由
# ``tests/test_llm_provider.py::test_vendor_names_have_exactly_one_source_of_truth``
# 钉住——只在一处加一家，用例当场变红。
_VENDORS: dict[str, _Vendor] = {
    "deepseek": _Vendor("deepseek", "openai", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
    "qwen": _Vendor("qwen", "openai", "", "QWEN_API_KEY"),
    "ark": _Vendor("ark", "openai", "https://ark.cn-beijing.volces.com/api/v3", "ARK_API_KEY"),
    "openai": _Vendor("openai", "openai", "", "OPENAI_API_KEY"),
    "anthropic": _Vendor("anthropic", "anthropic", "", "ANTHROPIC_API_KEY"),
    "gemini": _Vendor("gemini", "google_genai", "", "GEMINI_API_KEY"),
}

# 名单与装配表的对应关系在 import 时就对一遍：两份名单漂移的症状是「启动通过了、
# 装配时 KeyError / 未知供应商」，那样错误发生在请求链路上，比这里贵得多。
if tuple(_VENDORS) != LLM_VENDORS:  # pragma: no cover - 名单不一致时才会命中
    raise RuntimeError(
        "厂商名单不一致：app.core.llm_vendors.LLM_VENDORS 与 app.providers.llm._VENDORS "
        f"必须逐个相等，当前分别是 {LLM_VENDORS} 与 {tuple(_VENDORS)}。"
    )

# 第 13 步起只有**一个**模型角色 ``default``：改写、分解、Research 四阶段都走它。
# 名字来自 ``app.core.model_roles``：角色指针键名、白名单、删除被引用判定都按同一份
# 词汇表读，这里 import 而不是再写一遍元组。
_MODEL_ROLES = MODEL_ROLES

# 「关掉思考」在配置里的写法；其余取值原样透传成框架的 reasoning_effort。
_REASONING_OFF = ("", "off", "none", "false", "0")


#: 空实现的缓存键前缀：与指纹键共用一张表，但两者永远不会相撞。
_NOOP_KEY: tuple[Any, ...] = ("noop",)

#: 已装配过的 Provider，按「角色 + 端点指纹 + 超时」做键（见 ``get_llm_provider``）。
#:
#: 这张表里**只有 Provider 对象**，没有模型、也没有 HTTP 客户端：模型对象在构造时就把
#: 连接池焊在一个事件循环上，缓存它等于把第一个 loop 的池子交给第二个 loop（一次真实
#: 事故换来的约束，见 ``app/core/http_clients.py``）。
_PROVIDER_CACHE: dict[tuple[Any, ...], LLMProvider] = {}


def reset_llm_provider_cache() -> None:
    """清掉缓存。**只给测试用**：进程级缓存不该在用例之间串味。"""

    _PROVIDER_CACHE.clear()


def _cached(key: tuple[Any, ...], build: Callable[[], LLMProvider]) -> LLMProvider:
    """取缓存；没有就装一个放进去。"""

    provider = _PROVIDER_CACHE.get(key)
    if provider is None:
        provider = build()
        _PROVIDER_CACHE[key] = provider
    return provider


async def get_llm_provider(role: str = MODEL_DEFAULT, *, scene: str | None = None) -> LLMProvider:
    """按「业务场景路由 → 模型角色指针 → 模型配置行 → 回落 .env」装配。"""

    if scene is not None:
        if scene not in MODEL_SCENE_KEYS:
            raise ValueError(f"未知业务场景 {scene!r}，只支持 {MODEL_SCENE_KEYS}")
        lookup_key = f"{SCENE_LOOKUP_PREFIX}{scene}"
    elif isinstance(role, str) and role.startswith(SCENE_LOOKUP_PREFIX):
        scene_name = role[len(SCENE_LOOKUP_PREFIX) :]
        if scene_name not in MODEL_SCENE_KEYS:
            raise ValueError(f"未知业务场景 {scene_name!r}，只支持 {MODEL_SCENE_KEYS}")
        lookup_key = role
    else:
        if not is_valid_role_name(role):
            raise ValueError(f"非法模型角色 {role!r}")
        lookup_key = role

    # 遥测开关必须在**任何**客户端被构造之前落地，包括下面这条「没配 key、走空实现」
    # 的早退路径：审计要看的是「这个进程里的框架永远不外发」，而不是「有 key 时才
    # 不外发」。放在早退与读库之前，是这个函数唯一不会漏掉的位置。
    apply_framework_telemetry_switches()

    def _cached_assembly(
        *,
        vendor: _Vendor,
        api_key: str,
        model_name: str,
        base_url: str,
    ) -> LLMProvider:
        """按指纹取 / 装一次远端接入。"""

        return _cached(
            _assembly_key(
                lookup_key,
                vendor=vendor,
                api_key=api_key,
                model_name=model_name,
                base_url=base_url,
            ),
            lambda: _assemble(
                lookup_key,
                vendor=vendor,
                api_key=api_key,
                model_name=model_name,
                base_url=base_url,
            ),
        )

    # 1. 注入的解析器 → 那一条配置行（见模块文档：读库不在这层，靠组合根注入）。
    #    指针为空 / 行已消失 / 解析器没注入时返回 None，落到下面的 `.env`。
    endpoint = await _resolved_endpoint(lookup_key)
    if endpoint is not None:
        vendor = _VENDORS.get(endpoint.provider.strip().lower())
        if vendor is None:
            # 行是绕过写入校验造出来的（手工改库 / 旧版本迁移）。与「指针指向的行消失」
            # 同一条处理：告警 + 回落 `.env`，不在请求链路上抛。
            logger.warning(
                "model config has an unknown vendor; falling back to .env",
                role=role,
                model_config_id=endpoint.config_id,
                provider=endpoint.provider,
            )
        elif not endpoint.api_key:
            # 这一条还没填 Key：能力明确不可用（空实现），**不**回落到 `.env` 的 key。
            # 回退会让「我明明选了这条新配置」变成「实际用的还是旧的」，那是最难解释的
            # 一类静默行为；空实现至少让降级路径与原因一致（见 GLOSSARY「available」）。
            logger.warning(
                "model config has no api key; the role is unavailable",
                role=role,
                model_config_id=endpoint.config_id,
            )
            return _cached(_NOOP_KEY + (role,), NoopLLMProvider)
        else:
            return _cached_assembly(
                vendor=vendor,
                api_key=endpoint.api_key,
                model_name=endpoint.model,
                base_url=endpoint.base_url,
            )

    # 2. `.env` 的单供应商（改造前的行为，逐字保留）。
    vendor = _VENDORS.get(settings.LLM_PROVIDER.strip().lower())
    if vendor is None:
        raise ValueError(f"未知的大模型供应商 {settings.LLM_PROVIDER!r}，只支持 {tuple(_VENDORS)}")

    api_key = getattr(settings, vendor.key_setting, "")
    if not api_key:
        # 没配 key = 这台机器上没有大模型能力。空实现让它明确不可用，而不是启动失败，
        # 也不是静默降级成「检索照常、改写悄悄不生效」。
        return _cached(_NOOP_KEY + (role,), NoopLLMProvider)

    # 单一角色：模型名只有一个来源（LLM_MODEL），不再按 fast/strong 分叉。
    model_name = settings.LLM_MODEL
    return _cached_assembly(
        vendor=vendor,
        api_key=api_key,
        model_name=model_name,
        base_url=settings.LLM_BASE_URL,
    )


def _ark_thinking_disabled(vendor: _Vendor) -> bool:
    """Ark 供应商在思考强度处于关闭集合时，需显式下发禁用隐藏思考参数（#239）。"""

    return vendor.name == "ark" and settings.LLM_REASONING_EFFORT.strip().lower() in _REASONING_OFF


def _assembly_key(
    role: str,
    *,
    vendor: _Vendor,
    api_key: str,
    model_name: str,
    base_url: str,
) -> tuple[Any, ...]:
    """决定「这次装配会打出什么请求」的全部输入。

    少一项的后果都是同一类故障：改了配置却还拿到旧实例，表现为「面板说改了、实际没变」。
    地址用**解析后**的那一个（``base_url`` 为空时是供应商的默认地址），否则「填默认地址」
    与「留空」会被当成两条不同的接入，白装一次。
    """

    resolved_base_url = base_url or vendor.default_base_url
    return (
        "llm",
        role,
        vendor.name,
        vendor.chat_provider,
        resolved_base_url,
        model_name,
        api_key,
        settings.LLM_TIMEOUT_SECONDS,
        # 单一角色：思考强度由部署配置决定，进装配参数与缓存键。
        settings.LLM_REASONING_EFFORT,
        # Ark 关闭思考时会注入 extra_body={"thinking": {"type": "disabled"}}，纳入指纹防串缓存。
        _ark_thinking_disabled(vendor),
    )


def _init_chat_model(model_name: str, **kwargs: Any) -> BaseChatModel:
    """装配聊天模型的**唯一入口**，也是测试的注入缝。

    ``from langchain.chat_models import init_chat_model`` 放在函数里是刻意的：
    `langchain.chat_models` 冷导入约 2.3 s（经 `langchain_core` 还会拖进 `langsmith`），
    而它只在「真的装配一个模型」时用得上——装配已经按配置指纹缓存，不是每个进程都要付。

    **为什么保留这层薄函数而不是直接写在 `_build_chat_model` 里**：用例靠 patch
    ``app.providers.llm._init_chat_model`` 来观察「这次装配用了哪条配置」。惰性 import 写在
    调用点而没有这层缝时，patch 会落在一个永远不会被调用的名字上——用例照旧绿，但它已经
    什么都没测（这类假绿在本项目里出现过不止一次）。
    """

    from langchain.chat_models import init_chat_model

    return init_chat_model(model_name, **kwargs)


def _assemble(
    role: str,
    *,
    vendor: _Vendor,
    api_key: str,
    model_name: str,
    base_url: str,
) -> LLMProvider:
    """把「一家供应商 + 一个具体接入」拼成**一次装配动作**（不是一个模型对象）。

    ``.env`` 路径与 ``model_configs`` 路径**共用这一段**：两条路径只差「参数从哪来」，
    温度、超时、思考强度、telemetry 这些装配知识必须一模一样，否则「换到多模型配置」
    会顺手改掉请求的形状（那是两件事）。

    返回的 Provider 只持有参数；模型在**每次调用**时现装，并把连接注册表给的客户端
    传进去——这是「缓存 Provider 但不缓存连接池」的唯一实现方式（见
    ``app/core/http_clients.py`` 与 ``LangChainLLMProvider`` 的文档）。
    """

    options: dict[str, Any] = {
        "api_key": api_key,
        "timeout": settings.LLM_TIMEOUT_SECONDS,
    }
    resolved_base_url = base_url or vendor.default_base_url
    if resolved_base_url:
        options["base_url"] = resolved_base_url

    # 单一角色的装配参数：思考强度由部署配置决定，温度固定 0。
    # 温度固定 0 是**确定性**那条承诺的落地：改写、分解、Research 各阶段的同一份输入
    # 要能复现；各家默认温度是 1.0 量级，留默认值会让「同样的请求两次结果一致」失效。
    effort = settings.LLM_REASONING_EFFORT.strip().lower()
    if effort not in _REASONING_OFF:
        options["reasoning_effort"] = effort
    elif _ark_thinking_disabled(vendor):
        options["extra_body"] = {"thinking": {"type": "disabled"}}
    options["temperature"] = 0

    # OpenAI 兼容的那几家接受调用方提供的连接（LangChain 的 ``http_client`` /
    # ``http_async_client``）。anthropic / google_genai 的字段里没有这两个名字，传进去
    # 会直接构造失败——那两家的 SDK 自己持有连接，本部署（百炼 / Ark）也用不到。
    accepts_injected_client = vendor.chat_provider == "openai"

    def _build_chat_model() -> BaseChatModel:
        kwargs = dict(options)
        if accepts_injected_client:
            kwargs.update(model_traffic_client_options())
        return _init_chat_model(model_name, model_provider=vendor.chat_provider, **kwargs)

    return LangChainLLMProvider(
        chat_model_factory=_build_chat_model,
        model_name=model_name,
        provider_name=infer_provider_name(provider=vendor.name, base_url=resolved_base_url),
        base_url=resolved_base_url,
    )


__all__ = [
    "LLMProvider",
    "LangChainLLMProvider",
    "RoleEndpoint",
    "RoleResolver",
    "get_llm_provider",
    "reset_llm_provider_cache",
    "set_role_resolver",
]
