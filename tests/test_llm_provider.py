"""大模型 Provider：启动期配置校验 + 工厂选型 + LangChain 实现的错误契约。

全部离线。用 LangChain 自带的 Fake 聊天模型走结构化输出链路，用构造期不联网的
ChatOpenAI / ChatAnthropic / ChatGoogleGenerativeAI 验供应商装配——真正发请求的那条路
需要供应商 key，离线测试碰不到，它能证明的只有「参数装对了、档位选对了」。

**为什么 ``LLM_PROVIDER`` 要有启动期校验**：真踩过的坑。用户本机的 ``.env`` 里写的是
旧值 ``LLM_PROVIDER=openai_compatible``（一个历史名字，工厂根本不认）。修复前进程照常
起来，直到「第一次调用改写 / 重排」才炸——那时已经在请求链路上，表现为一次 500，
排查要从 API 日志倒推回一个环境变量。把校验放在 ``Settings`` 上，拼错的名字会让进程
起不来，错误信息里直接带着允许值。

「结构化输出非法」这条之所以值得单测，是因为框架在这里有个反直觉行为：模型一个 tool_call
都不返回时，``with_structured_output`` 不抛异常、而是**返回 None**。若 Provider 不自己兜住，
业务层会拿到 None 当成合法结果继续跑下去。
"""

from __future__ import annotations

import asyncio
import inspect
import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel, ValidationError

from app.core.config import Settings, settings
from app.core.exceptions import AppError, ErrorCode
from app.core.llm_vendors import LLM_VENDORS
from app.providers.llm import (
    _VENDORS,
    RoleEndpoint,
    get_llm_provider,
    set_role_resolver,
)
from app.providers.llm.langchain_llm import LangChainLLMProvider
from app.providers.llm.noop import NoopLLMProvider

_VENDOR_KEYS = (
    "DEEPSEEK_API_KEY",
    "QWEN_API_KEY",
    "ARK_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
)


@pytest.fixture(autouse=True)
def _no_injected_role_resolver() -> Iterator[None]:
    """Provider 单测只测 ``.env`` 路径：复位组合根可能已经注入的角色解析器。

    ``app/main.py`` 启动时会注入 ``model_config_service.role_endpoint``，而它是进程级
    注入点。这里复位成 ``None``，每个用例都从「没有角色指针」这个确定性状态出发，
    不依赖 test 文件的 import / 执行顺序。
    """

    set_role_resolver(None)
    yield
    set_role_resolver(None)


class _RewriteResult(BaseModel):
    """测试用的最小结构化输出：查询改写要产出的形状。"""

    query: str
    synonyms: list[str] = []


@pytest.fixture
def isolated_settings(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """把所有模型 key 清空，让每个用例从「什么都没配」这一确定性状态出发。"""

    for name in _VENDOR_KEYS:
        monkeypatch.setattr(settings, name, "")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deepseek")
    return monkeypatch


class _ToolCallFakeChatModel(FakeListChatModel):
    """LangChain 自带 FakeListChatModel + 一层 bind_tools。

    自带 Fake 都不实现 bind_tools，而 BaseChatModel.with_structured_output 第一件事就是
    bind_tools(...) | 解析器。不补这一层，「结构化输出」这条路径根本走不到，测出来的
    就不是框架的真实行为。
    """

    tool_args: object = {}

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):  # type: ignore[no-untyped-def]
        name = tools[0] if isinstance(tools[0], str) else tools[0].__name__
        message = AIMessage(
            content="",
            tool_calls=[{"name": name, "args": self.tool_args, "id": "call_1"}],
        )
        return self | RunnableLambda(lambda _input: message)


class _SilentFakeChatModel(FakeListChatModel):
    """一个 tool_call 都不返回的模型：框架在这种情况返回 None 而不是抛异常。"""

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):  # type: ignore[no-untyped-def]
        return self


def _provider_with(fake_model: FakeListChatModel) -> LangChainLLMProvider:
    return LangChainLLMProvider(chat_model=fake_model, model_name="fake-model")


@pytest.mark.asyncio
async def test_factory_returns_noop_when_no_key_configured(
    isolated_settings: pytest.MonkeyPatch,
) -> None:
    """没配任何 key 的机器（离线测试 / CI）必须能拿到空实现而不是启动失败。"""

    assert isinstance(await get_llm_provider(), NoopLLMProvider)
    assert isinstance(await get_llm_provider(), NoopLLMProvider)


# ───────────────────────────────────── 角色解析器：注入点与回落（#82 的层向修复）


@pytest.mark.asyncio
async def test_without_an_injected_resolver_the_factory_uses_the_env_vendor(
    isolated_settings: pytest.MonkeyPatch,
) -> None:
    """没注入解析器 = 没有角色指针：装配走 ``.env``，与改造前逐字一致。"""

    isolated_settings.setattr(settings, "DEEPSEEK_API_KEY", "sk-test")
    isolated_settings.setattr(settings, "LLM_MODEL", "deepseek-flash")

    assert (await get_llm_provider()).model_name == "deepseek-flash"


@pytest.mark.asyncio
async def test_a_resolver_returning_none_falls_back_to_env(
    isolated_settings: pytest.MonkeyPatch,
) -> None:
    """解析器返回 ``None``（没有指针 / 候选取行已消失）时回落 ``.env``，不是「能力缺失」。

    这是 Provider 与组合根的契约：读不到配置由解析器折成 ``None``，Provider 不把
    「没有配置」当错误，更不在请求路径上抛。
    """

    async def _resolver(role: str) -> RoleEndpoint | None:
        return None

    set_role_resolver(_resolver)
    isolated_settings.setattr(settings, "DEEPSEEK_API_KEY", "sk-test")
    isolated_settings.setattr(settings, "LLM_MODEL", "env-fast-model")

    provider = await get_llm_provider()

    assert isinstance(provider, LangChainLLMProvider)
    assert provider.model_name == "env-fast-model"


@pytest.mark.asyncio
async def test_an_injected_endpoint_is_assembled_without_the_services_layer(
    isolated_settings: pytest.MonkeyPatch,
) -> None:
    """注入的非空端点直接用：provider 层的形状就够了，不需要 ``app.services``。"""

    async def _resolver(role: str) -> RoleEndpoint | None:
        return RoleEndpoint(
            provider="ark",
            base_url="https://ark.example.com/v3",
            model="doubao-pro",
            api_key="sk-ark-abcd",
            config_id="config-ark",
        )

    set_role_resolver(_resolver)
    # `.env` 里给的是另一家的 key：装配必须只看注入的那一条，不许把它和 env 混在一起。
    isolated_settings.setattr(settings, "DEEPSEEK_API_KEY", "sk-env-deepseek")

    provider = await get_llm_provider()

    assert provider.model_name == "doubao-pro"
    assert type(provider.chat_model).__name__ == "ChatOpenAI"
    assert str(provider.chat_model.openai_api_base) == "https://ark.example.com/v3"


@pytest.mark.asyncio
async def test_the_factory_and_its_resolver_are_coroutines(
    isolated_settings: pytest.MonkeyPatch,
) -> None:
    """装配入口是协程，注入的解析器也必须是协程（票 #137）。

    这条同时钉住两件事：``get_llm_provider`` 不再是一个能随手在循环上调用的同步工厂；
    而「换掉解析器」这件事必须连**形状**一起换——替身若还是同步 lambda，``await`` 会拿到
    一个普通对象并当场 ``TypeError``。替身不许比真货宽容。
    """

    assert inspect.iscoroutinefunction(get_llm_provider)

    requested: list[str] = []

    async def _resolver(role: str) -> RoleEndpoint | None:
        requested.append(role)
        return RoleEndpoint(
            provider="ark",
            base_url="https://ark.example.com/v3",
            model="doubao-pro",
            api_key="sk-ark-abcd",
            config_id="config-ark",
        )

    set_role_resolver(_resolver)
    isolated_settings.setattr(settings, "DEEPSEEK_API_KEY", "sk-env-deepseek")

    provider = await get_llm_provider()

    assert provider.model_name == "doubao-pro"
    assert requested == ["default"], "解析器真的被 await 了一次，而不是拿了个形状不对的返回值"


def test_the_provider_layer_does_not_import_the_services_layer() -> None:
    """``app/providers/**`` 里不许出现 ``from app.services`` / ``import app.services``。

    层向：``app.services`` 依赖 ``app.providers``，反过来 import 会把服务层（以及它的
    DB / 审计 / 事务）拖进任何只想拿一个 Provider 的地方——#82 修掉的就是这一条。
    """

    providers_dir = Path(__file__).resolve().parent.parent / "app" / "providers"
    import_from_services = re.compile(r"^\s*(?:from|import)\s+app\.services\b", re.M)

    offenders = sorted(
        str(path.relative_to(providers_dir.parent.parent))
        for path in providers_dir.rglob("*.py")
        if import_from_services.search(path.read_text(encoding="utf-8"))
    )

    assert offenders == [], offenders


# ─────────────────────────────────────────────────── 启动期校验（本票新增）


def test_unknown_llm_provider_fails_at_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """写错供应商名必须**启动就炸**，不能等到第一次改写 / 重排才 500。

    现场值：用户本机 ``.env`` 是 ``LLM_PROVIDER=openai_compatible``——一个历史上
    出现过、但工厂不支持的名字。修复前 ``Settings()`` 照常构造成功，进程照常起来，
    错误要到请求链路上才暴露；修复后它在读完配置的那一刻就失败。

    用环境变量而不是关键字参数构造：这才是「进程启动」的那条路径
    （``settings = Settings()`` 在 import 时读环境）。
    """

    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")

    with pytest.raises(ValidationError) as excinfo:
        Settings(_env_file=None)

    message = str(excinfo.value)
    assert "LLM_PROVIDER" in message
    assert "openai_compatible" in message
    # 报错必须把允许值列出来，否则运维还得回代码里翻工厂支持哪几家。
    for vendor in LLM_VENDORS:
        assert vendor in message


@pytest.mark.parametrize("vendor", LLM_VENDORS)
def test_every_supported_vendor_passes_startup_validation(vendor: str) -> None:
    """支持列表里的每一个值都要能构造成功——校验器不能比工厂更严。"""

    assert Settings(_env_file=None, LLM_PROVIDER=vendor).LLM_PROVIDER == vendor


def test_llm_provider_is_normalized_before_validation() -> None:
    """大小写与空白不算拼错：``DeepSeek `` 与工厂的 ``deepseek`` 是同一家。"""

    assert Settings(_env_file=None, LLM_PROVIDER=" DeepSeek ").LLM_PROVIDER == "deepseek"


def test_vendor_names_have_exactly_one_source_of_truth() -> None:
    """名单只有一份：``app.core.llm_vendors``，config 与工厂都 import 它。

    这条用例是「别在 config.py 里复制一份厂商名」的牙齿：工厂的装配表按名字索引，
    一旦有人只在一边加了一家（或写错一个字母），这里当场红。
    """

    assert tuple(_VENDORS) == LLM_VENDORS


def test_default_llm_provider_is_a_supported_vendor() -> None:
    """默认值本身也走校验：``Settings(_env_file=None)`` 不许抛错。"""

    assert Settings(_env_file=None).LLM_PROVIDER in LLM_VENDORS


@pytest.mark.asyncio
async def test_the_single_role_reads_the_one_model_name(
    isolated_settings: pytest.MonkeyPatch,
) -> None:
    """第 13 步起只有一个 default 角色：模型名只有一个来源（LLM_MODEL）。"""

    isolated_settings.setattr(settings, "DEEPSEEK_API_KEY", "sk-test")
    isolated_settings.setattr(settings, "LLM_MODEL", "deepseek-flash")

    assert (await get_llm_provider()).model_name == "deepseek-flash"
    assert (await get_llm_provider()).model_name == "deepseek-flash"


@pytest.mark.parametrize(
    ("vendor", "key_setting", "expected_model_class"),
    [
        ("deepseek", "DEEPSEEK_API_KEY", "ChatOpenAI"),
        ("qwen", "QWEN_API_KEY", "ChatOpenAI"),
        ("ark", "ARK_API_KEY", "ChatOpenAI"),
        ("openai", "OPENAI_API_KEY", "ChatOpenAI"),
        ("anthropic", "ANTHROPIC_API_KEY", "ChatAnthropic"),
        ("gemini", "GEMINI_API_KEY", "ChatGoogleGenerativeAI"),
    ],
)
@pytest.mark.asyncio
async def test_each_vendor_is_reachable_with_environment_variables_only(
    isolated_settings: pytest.MonkeyPatch,
    vendor: str,
    key_setting: str,
    expected_model_class: str,
) -> None:
    """换供应商只改环境变量：没有一条分支需要动业务代码。"""

    isolated_settings.setattr(settings, "LLM_PROVIDER", vendor)
    isolated_settings.setattr(settings, key_setting, "sk-test")

    provider = await get_llm_provider()

    assert isinstance(provider, LangChainLLMProvider)
    assert type(provider.chat_model).__name__ == expected_model_class


@pytest.mark.asyncio
async def test_reasoning_effort_follows_deployment_config(
    isolated_settings: pytest.MonkeyPatch,
) -> None:
    """单一角色：思考强度由部署配置决定（不再按 fast/strong 分叉）。"""

    isolated_settings.setattr(settings, "DEEPSEEK_API_KEY", "sk-test")
    isolated_settings.setattr(settings, "LLM_REASONING_EFFORT", "high")

    assert (await get_llm_provider()).chat_model.reasoning_effort == "high"


@pytest.mark.parametrize("off_value", ["", "off", "none", "false", "0", " OFF "])
@pytest.mark.asyncio
async def test_ark_disables_hidden_thinking_when_reasoning_effort_is_off(
    isolated_settings: pytest.MonkeyPatch,
    monkeypatch: pytest.MonkeyPatch,
    off_value: str,
) -> None:
    """Ark 供应商且思考强度关闭时，向底层客户端显式注入禁用隐藏思考参数（_init_chat_model 接缝）。"""

    captured: list[dict[str, object]] = []

    def _fake_init(model_name: str, **kwargs: object) -> FakeListChatModel:
        captured.append({"model_name": model_name, **kwargs})
        return FakeListChatModel(responses=["unused"])

    monkeypatch.setattr("app.providers.llm._init_chat_model", _fake_init)
    isolated_settings.setattr(settings, "LLM_PROVIDER", "ark")
    isolated_settings.setattr(settings, "ARK_API_KEY", "sk-ark")
    isolated_settings.setattr(settings, "LLM_MODEL", "doubao-seed-1-6")
    isolated_settings.setattr(settings, "LLM_REASONING_EFFORT", off_value)

    provider = await get_llm_provider()
    _ = provider.chat_model

    assert len(captured) == 1
    assert captured[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in captured[0]


@pytest.mark.asyncio
async def test_ark_role_endpoint_also_disables_hidden_thinking_when_reasoning_off(
    isolated_settings: pytest.MonkeyPatch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """经角色解析器注入的 Ark 端点与 .env 路径共用装配逻辑，同样注入禁用隐藏思考参数。"""

    captured: list[dict[str, object]] = []

    def _fake_init(model_name: str, **kwargs: object) -> FakeListChatModel:
        captured.append({"model_name": model_name, **kwargs})
        return FakeListChatModel(responses=["unused"])

    async def _resolver(_role: str) -> RoleEndpoint | None:
        return RoleEndpoint(
            provider="ark",
            base_url="https://ark.example.com/v3",
            model="doubao-seed-1-6",
            api_key="sk-ark",
            config_id="cfg-ark",
        )

    set_role_resolver(_resolver)
    monkeypatch.setattr("app.providers.llm._init_chat_model", _fake_init)
    isolated_settings.setattr(settings, "LLM_REASONING_EFFORT", "off")

    provider = await get_llm_provider()
    _ = provider.chat_model

    assert len(captured) == 1
    assert captured[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in captured[0]


@pytest.mark.asyncio
async def test_ark_does_not_disable_thinking_when_reasoning_effort_is_enabled(
    isolated_settings: pytest.MonkeyPatch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ark 开启思考强度时透传 reasoning_effort，不注入禁用隐藏思考参数。"""

    captured: list[dict[str, object]] = []

    def _fake_init(model_name: str, **kwargs: object) -> FakeListChatModel:
        captured.append({"model_name": model_name, **kwargs})
        return FakeListChatModel(responses=["unused"])

    monkeypatch.setattr("app.providers.llm._init_chat_model", _fake_init)
    isolated_settings.setattr(settings, "LLM_PROVIDER", "ark")
    isolated_settings.setattr(settings, "ARK_API_KEY", "sk-ark")
    isolated_settings.setattr(settings, "LLM_MODEL", "doubao-seed-1-6")
    isolated_settings.setattr(settings, "LLM_REASONING_EFFORT", "high")

    provider = await get_llm_provider()
    _ = provider.chat_model

    assert len(captured) == 1
    assert captured[0]["reasoning_effort"] == "high"
    assert "extra_body" not in captured[0]


@pytest.mark.parametrize(
    ("vendor", "key_setting"),
    [
        ("deepseek", "DEEPSEEK_API_KEY"),
        ("qwen", "QWEN_API_KEY"),
        ("openai", "OPENAI_API_KEY"),
        ("anthropic", "ANTHROPIC_API_KEY"),
        ("gemini", "GEMINI_API_KEY"),
    ],
)
@pytest.mark.asyncio
async def test_non_ark_vendors_do_not_inject_ark_thinking_extra_body(
    isolated_settings: pytest.MonkeyPatch,
    monkeypatch: pytest.MonkeyPatch,
    vendor: str,
    key_setting: str,
) -> None:
    """非 Ark 供应商在思考强度关闭时不注入 Ark 专属的 extra_body。"""

    captured: list[dict[str, object]] = []

    def _fake_init(model_name: str, **kwargs: object) -> FakeListChatModel:
        captured.append({"model_name": model_name, **kwargs})
        return FakeListChatModel(responses=["unused"])

    monkeypatch.setattr("app.providers.llm._init_chat_model", _fake_init)
    isolated_settings.setattr(settings, "LLM_PROVIDER", vendor)
    isolated_settings.setattr(settings, key_setting, "sk-test")
    isolated_settings.setattr(settings, "LLM_REASONING_EFFORT", "off")

    provider = await get_llm_provider()
    _ = provider.chat_model

    assert len(captured) == 1
    assert "extra_body" not in captured[0]


@pytest.mark.asyncio
async def test_ark_thinking_disabled_state_is_included_in_provider_cache_key(
    isolated_settings: pytest.MonkeyPatch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同地址/同 key/同模型名下，从非 Ark 切到 Ark（思考关闭）必须命中不同的缓存键。"""

    captured: list[dict[str, object]] = []

    def _fake_init(model_name: str, **kwargs: object) -> FakeListChatModel:
        captured.append({"model_name": model_name, **kwargs})
        return FakeListChatModel(responses=["unused"])

    monkeypatch.setattr("app.providers.llm._init_chat_model", _fake_init)
    isolated_settings.setattr(settings, "LLM_BASE_URL", "https://shared-gateway.example/v1")
    isolated_settings.setattr(settings, "LLM_MODEL", "shared-model")
    isolated_settings.setattr(settings, "LLM_REASONING_EFFORT", "off")
    isolated_settings.setattr(settings, "OPENAI_API_KEY", "sk-shared")
    isolated_settings.setattr(settings, "ARK_API_KEY", "sk-shared")

    isolated_settings.setattr(settings, "LLM_PROVIDER", "openai")
    openai_provider = await get_llm_provider()
    _ = openai_provider.chat_model

    isolated_settings.setattr(settings, "LLM_PROVIDER", "ark")
    ark_provider = await get_llm_provider()
    _ = ark_provider.chat_model

    assert ark_provider is not openai_provider
    assert "extra_body" not in captured[0]
    assert captured[1]["extra_body"] == {"thinking": {"type": "disabled"}}


@pytest.mark.asyncio
async def test_unknown_tier_is_rejected(isolated_settings: pytest.MonkeyPatch) -> None:
    """非法角色名与未登记的业务场景都要立刻炸，不能悄悄按 default 跑。"""

    isolated_settings.setattr(settings, "DEEPSEEK_API_KEY", "sk-test")

    with pytest.raises(ValueError):
        await get_llm_provider("INVALID ROLE!")

    with pytest.raises(ValueError):
        await get_llm_provider(scene="nonexistent_scene")


def test_chat_structured_returns_schema_instance() -> None:
    """结构化输出的正常路径：拿回来的是 schema 实例，不是一个裸 dict。"""

    fake = _ToolCallFakeChatModel(
        responses=["unused"], tool_args={"query": "退款", "synonyms": ["退钱"]}
    )

    result = asyncio.run(
        _provider_with(fake).chat_structured(
            _RewriteResult, system="你是查询改写器", user="背调要问啥"
        )
    )

    assert isinstance(result, _RewriteResult)
    assert result.query == "退款"
    assert result.synonyms == ["退钱"]


def test_chat_structured_raises_llm_failed_when_model_returns_nothing() -> None:
    """模型不返回 tool_call 时框架给 None——必须当成失败，不能当合法结果流出去。"""

    fake = _SilentFakeChatModel(responses=["我拒绝输出结构化数据"])

    with pytest.raises(AppError) as excinfo:
        asyncio.run(_provider_with(fake).chat_structured(_RewriteResult, system="s", user="u"))

    assert excinfo.value.code == ErrorCode.LLM_FAILED


def test_chat_structured_raises_llm_failed_on_invalid_arguments() -> None:
    """字段类型对不上时框架抛 pydantic 校验错；对调用方统一成 LLM_FAILED。"""

    fake = _ToolCallFakeChatModel(
        responses=["unused"], tool_args={"query": 123, "synonyms": "退钱"}
    )

    with pytest.raises(AppError) as excinfo:
        asyncio.run(_provider_with(fake).chat_structured(_RewriteResult, system="s", user="u"))

    assert excinfo.value.code == ErrorCode.LLM_FAILED


def test_chat_json_returns_parsed_dict() -> None:
    """JSON 便捷入口：把 ```json 围栏剥掉、解析成 dict。"""

    fake = FakeListChatModel(responses=['```json\n{"query": "退款"}\n```'])

    result = asyncio.run(_provider_with(fake).chat_json(system="s", user="u"))

    assert result == {"query": "退款"}


def test_chat_json_raises_llm_failed_on_non_json() -> None:
    """不是 JSON 就报错，不返回空 dict——空 dict 会让上游静默走错分支。"""

    fake = FakeListChatModel(responses=["抱歉，我无法回答这个问题。"])

    with pytest.raises(AppError) as excinfo:
        asyncio.run(_provider_with(fake).chat_json(system="s", user="u"))

    assert excinfo.value.code == ErrorCode.LLM_FAILED


def test_noop_provider_raises_llm_failed_for_both_methods() -> None:
    """空实现两个方法都要炸：能力不可用要明确，不能静默降级。"""

    noop = NoopLLMProvider()

    with pytest.raises(AppError) as first:
        asyncio.run(noop.chat_json(system="s", user="u"))
    assert first.value.code == ErrorCode.LLM_FAILED

    with pytest.raises(AppError) as second:
        asyncio.run(noop.chat_structured(_RewriteResult, system="s", user="u"))
    assert second.value.code == ErrorCode.LLM_FAILED


@pytest.mark.asyncio
async def test_building_provider_switches_framework_telemetry_off(
    isolated_settings: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """框架的追踪客户端读的是环境变量，不是我们的 Settings。

    配置模板里写了 false 只是文档；真正拦住外发的是构造模型时把开关钉成 false。
    """

    isolated_settings.setattr(settings, "DEEPSEEK_API_KEY", "sk-test")
    isolated_settings.setattr(settings, "LANGCHAIN_TRACING_V2", False)
    monkeypatch.delenv("LANGCHAIN_TRACING_V2", raising=False)

    await get_llm_provider()

    assert os.environ["LANGCHAIN_TRACING_V2"] == "false"


# ─────────────────────────── 上游供应商账务/鉴权报错归因（Ticket #265）


class _FailingFakeChatModel(FakeListChatModel):
    """在 ainvoke / with_structured_output 阶段抛出预置上游异常的离线替身。"""

    error: Exception

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):  # type: ignore[no-untyped-def]
        err = self.error

        def _raise(_input: object) -> object:
            raise err

        return RunnableLambda(_raise)

    async def ainvoke(self, input, config=None, **kwargs):  # type: ignore[no-untyped-def]
        raise self.error


@pytest.mark.asyncio
async def test_ark_llm_account_overdue_attaches_sanitized_attribution_without_leaking_secrets() -> (
    None
):
    """Ark 403 AccountOverdueError 在 chat_structured 与 chat_json 均附带脱敏归因且不泄露敏感值。"""

    import httpx
    import openai

    request = httpx.Request("POST", "https://ark.cn-beijing.volces.com/api/v3/chat/completions")
    body = {
        "error": {
            "code": "AccountOverdueError",
            "message": "Account overdue. key=sk-ark-secret-777 query=机密原问句 chunk=机密切片正文",
        }
    }
    response = httpx.Response(403, json=body, request=request)
    upstream_exc = openai.PermissionDeniedError(
        message=f"Error code: 403 - {body}",
        response=response,
        body=body,
    )
    fake = _FailingFakeChatModel(responses=["unused"], error=upstream_exc)
    provider = LangChainLLMProvider(
        chat_model=fake,
        model_name="doubao-seed-1-6",
        provider_name="ark",
    )

    for call in (
        provider.chat_structured(_RewriteResult, system="s", user="机密原问句"),
        provider.chat_json(system="s", user="机密原问句"),
    ):
        with pytest.raises(AppError) as excinfo:
            await call
        err = excinfo.value
        assert err.code == ErrorCode.LLM_FAILED
        assert isinstance(err.data, dict)
        upstream = err.data["upstream"]
        assert upstream["provider"] == "ark"
        assert upstream["capability"] == "llm"
        assert upstream["status_code"] == 403
        assert upstream["upstream_code"] == "AccountOverdueError"
        assert upstream["retryable"] is False
        serialized = f"{err.msg} {err.data}"
        for secret in ("sk-ark-secret-777", "机密原问句", "机密切片正文"):
            assert secret not in serialized


@pytest.mark.asyncio
async def test_factory_injects_dashscope_and_ark_provider_identities_and_transient_retryable(
    isolated_settings: pytest.MonkeyPatch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """工厂按供应商/端点 URL 注入真实 provider 名，可分辨 DashScope 与 Ark，且瞬态错为 retryable=True。"""

    import httpx
    import openai

    request = httpx.Request(
        "POST", "https://ws-123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/chat/completions"
    )
    auth_body = {"error": {"code": "InvalidApiKey", "message": "bad key"}}
    auth_exc = openai.AuthenticationError(
        message="Error code: 401 - InvalidApiKey",
        response=httpx.Response(401, json=auth_body, request=request),
        body=auth_body,
    )
    rate_body = {"error": {"code": "RateLimitError", "message": "too many requests"}}
    rate_exc = openai.RateLimitError(
        message="Error code: 429 - RateLimitError",
        response=httpx.Response(429, json=rate_body, request=request),
        body=rate_body,
    )

    next_exc: list[Exception] = [auth_exc]

    def _fake_init(_model_name: str, **_kwargs: object) -> FakeListChatModel:
        return _FailingFakeChatModel(responses=["unused"], error=next_exc[0])

    monkeypatch.setattr("app.providers.llm._init_chat_model", _fake_init)
    isolated_settings.setattr(settings, "LLM_PROVIDER", "qwen")
    isolated_settings.setattr(settings, "QWEN_API_KEY", "sk-dashscope-test")
    isolated_settings.setattr(
        settings, "LLM_BASE_URL", "https://ws-123.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )

    provider = await get_llm_provider()
    with pytest.raises(AppError) as auth_caught:
        await provider.chat_structured(_RewriteResult, system="s", user="u")
    assert auth_caught.value.data["upstream"]["provider"] == "dashscope"
    assert auth_caught.value.data["upstream"]["capability"] == "llm"
    assert auth_caught.value.data["upstream"]["status_code"] == 401
    assert auth_caught.value.data["upstream"]["upstream_code"] == "InvalidApiKey"
    assert auth_caught.value.data["upstream"]["retryable"] is False

    next_exc[0] = rate_exc
    with pytest.raises(AppError) as rate_caught:
        await provider.chat_structured(_RewriteResult, system="s", user="u")
    assert rate_caught.value.data["upstream"]["provider"] == "dashscope"
    assert rate_caught.value.data["upstream"]["status_code"] == 429
    assert rate_caught.value.data["upstream"]["retryable"] is True
