"""模型配置的业务层（票 #94）：角色指向的解析、被引用判定、增删改与明文查看。

这个模块回答三个问题，且每个**只回答一处**：

1. **这条配置被哪个角色引用**（:func:`roles_referencing`）。删配置时的拒绝与写入角色
   指向时的目标校验都从这一份判定出发——「有没有人指着它」只该有一个答案；
2. **现在该用哪一条**（:func:`resolve_role_config`）。装配 Provider 的**唯一**入口，
   顺序是「角色指针 → 那一行」，指针为空或指向的行已经消失就返回 ``None``，让调用方
   回落 ``.env`` 的单供应商（见 :mod:`app.providers.llm`）。Provider 不 import 本模块
   （层向），所以组合根注入的是它的适配器 :func:`role_endpoint`（#82 修复）；
3. **密钥怎么打码**（:func:`app.utils.id_generator.mask_secret`）。列表、审计、日志都从
   那一份派生，本模块不再自己写规则；明文只有 ``reveal_secret`` 一条出口。

## 平台级资源：写入口只给管理员

``model_configs`` 不属于任何租户：一次改动会改变**所有租户**下一次检索所用的模型与
凭证。所以这组接口只挂在管理员依赖上（``require_console_admin_write``），与配置中台
（#93）同一条理由——跨租户越权比权限粒度问题严重得多，详细论证见
``app/api/routes/console_settings.py`` 的模块文档（这里不再重写一遍）。

## 为什么解析顺序写成「指针 → 行 → 回落 .env」

指针指向的行可能在运行中被绕过接口删掉（手工 ``DELETE``、回滚失败的迁移）。这时**不能
在请求路径上炸**：检索是一个正在服务的过程，库里有半条脏数据不该让所有租户的检索 500。
所以「指向的行不见了」按「没有指向」处理，记一条 warning 并回落 ``.env``——这与
``runtime_settings`` 对非法行的处理同一条纪律（丢弃那一行、保留上一份好值、照常服务）。

## 两种会话：面板异步、装配也是异步（第 11 步票 #130 / #137）

面板那六条接口（列表 / 新增 / 改 / 删 / 看明文）全在异步栈上，所以它们的读写是
``async``；:func:`resolve_role_config` 是 **Provider 装配**的入口——它拿不到
``Depends``，但**确实**在请求路径上（``get_llm_provider`` 每次调用都要算配置指纹）。
票 #137 把那一处搬完之后，它跟面板一样走 ``AsyncSession``：读角色指针（一次查询）、
按 id 取行，两次都 ``await``，会话用完关掉。

这样一来，本模块里**没有**同步会话入口：:func:`pointer_map` 与
``model_config_repository.list_all`` / ``get_by_id`` 的同步孪生随这次搬迁一起删掉了
（同步那半边已经没有调用点）。「谁是角色、谁指着谁」的解释仍然只有一份
（:func:`_pointers_of`）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, ErrorCode
from app.core.llm_vendors import LLM_VENDORS
from app.core.model_roles import (
    MODEL_DEFAULT,
    MODEL_SCENES,
    SCENE_LOOKUP_PREFIX,
    ensure_role_name,
    ensure_scene,
    role_of_pointer_key,
    role_pointer_key,
    role_pointer_target,
    scene_of_route_key,
    scene_route_key,
)
from app.db.base import now
from app.db.session_factory import async_session_factory
from app.models.model_config import ModelConfig, ModelConfigSpec, spec_of
from app.repositories import model_config_repository, runtime_setting_repository
from app.services.console_service import append_audit
from app.utils.id_generator import mask_secret, new_id

logger = structlog.get_logger(__name__)

if TYPE_CHECKING:  # pragma: no cover - 只给类型检查看，运行期不 import Provider
    from app.providers.llm import RoleEndpoint

#: 审计里的动作名。``model.`` 前缀让「动的是模型接入」一眼可分；``model.reveal`` 是
#: 唯一一条「看了明文」的账本，事后追「谁把 Key 看过」就靠它。
ACTION_CREATE: Final[str] = "model.create"
ACTION_PATCH: Final[str] = "model.patch"
ACTION_DELETE: Final[str] = "model.delete"
ACTION_REVEAL: Final[str] = "model.reveal"
ACTION_ROLE_CREATE: Final[str] = "model.role.create"
ACTION_ROLE_PATCH: Final[str] = "model.role.patch"
ACTION_ROLE_DELETE: Final[str] = "model.role.delete"
ACTION_ROUTING_UPDATE: Final[str] = "model.routing.update"

#: 审计目标前缀：``model:<id>``。与套餐/账号的 ``plan:`` / ``account:`` 同一形态。
AUDIT_TARGET_PREFIX: Final[str] = "model:"
AUDIT_ROLE_TARGET_PREFIX: Final[str] = "model_role:"
AUDIT_ROUTING_TARGET: Final[str] = "model_routing:scenes"

#: 删除被引用时的拒绝措辞。**必须给出下一步动作**（先改指向），否则管理员只知道「删不掉」。
MSG_REFERENCED: Final[str] = (
    "这条模型配置仍被角色 {roles} 引用，请先在「模型角色」中修改这些角色的指向"
    "（或改为不指向回落 .env）后再删除"
)
MSG_ROLE_REFERENCED: Final[str] = (
    "模型角色 {role} 仍被业务场景 {scenes} 引用，请先在「业务场景路由」中解除引用后再删除"
)
MSG_BUILTIN_ROLE_DELETE: Final[str] = "默认角色 default 为内置角色，不可删除"
MSG_ROLE_EXISTS: Final[str] = "模型角色已存在：{role}"
MSG_ROLE_NOT_FOUND: Final[str] = "模型角色不存在：{role}"

#: 角色指向写了一个不存在的 id。整句里带上键名与那个 id，管理员才找得到是哪一项。
MSG_UNKNOWN_TARGET: Final[str] = (
    "该模型配置不存在：{value}（{key} 只能指向 model_configs 里现存的 id，写空串表示回落 .env）"
)

#: 供应商必须是注册表里的六家之一。出厂预设只是**可选项的清单**，不是自由字符串：
#: 装配知识（框架 provider 名 / 默认地址 / key 落点）在 ``app/providers/llm`` 里按名字
#: 索引，拼错一个字母的后果是「保存成功、第一次调用才 KeyError」。
MSG_UNKNOWN_VENDOR: Final[str] = "未知的模型供应商：{value}（只支持 {vendors}）"


def _session_of(db: AsyncSession | None) -> AsyncSession:
    """拿一个会话：调用方给了就用它，否则照进程级注入点开一个（用完要关）。"""

    return db if db is not None else async_session_factory()()


async def _close_if_temporary(session: AsyncSession, db: AsyncSession | None) -> None:
    if db is None:
        await session.close()


# ───────────────────────────────────────────────────────────── 打码与快照


def _masked_snapshot(spec: ModelConfigSpec) -> dict[str, Any]:
    """审计快照里的那一行：``api_key`` 打码，其余原样。

    审计列表是管理员都能读的一页；把明文再抄进 ``audit_logs`` 只是把泄露面从一个表扩大到
    两个表——与 #93 对 ``MODEL_API_KEY`` 的处理同一条。
    """

    return {
        "id": spec.id,
        "label": spec.label,
        "provider": spec.provider,
        "base_url": spec.base_url,
        "model": spec.model,
        "api_key": mask_secret(spec.api_key),
    }


# ───────────────────────────────────────────────────────── 角色指针与被引用判定


def _role_state_of(rows: list[Any]) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """一次遍历 ``runtime_settings`` 提取：有序角色列表、角色→配置指针、场景→角色路由。"""

    custom_roles: list[str] = []
    pointers: dict[str, str] = {}
    scene_routes: dict[str, str] = {}
    for row in rows:
        role = role_of_pointer_key(row.key)
        if role is not None:
            if role != MODEL_DEFAULT and role not in custom_roles:
                custom_roles.append(role)
            target = role_pointer_target(row.value)
            if target is not None:
                pointers[role] = target
            continue
        scene = scene_of_route_key(row.key)
        if scene is not None:
            target_role = role_pointer_target(row.value)
            if target_role is not None:
                scene_routes[scene] = target_role
    ordered_roles = [MODEL_DEFAULT, *sorted(custom_roles)]
    return ordered_roles, pointers, scene_routes


async def pointer_map(db: AsyncSession) -> dict[str, str]:
    """角色 → 它现在指向的配置 id（控制面列表、删除校验与 Provider 装配共用）。"""

    _, pointers, _ = _role_state_of(await runtime_setting_repository.list_all_async(db))
    return pointers


async def roles_referencing(db: AsyncSession, config_id: str) -> tuple[str, ...]:
    """指向这条配置的角色名（default 置顶，其余按字母序）。**「被引用」的唯一判定。**"""

    roles, pointers, _ = _role_state_of(await runtime_setting_repository.list_all_async(db))
    return tuple(role for role in roles if pointers.get(role) == config_id)


async def ensure_pointer_target(db: AsyncSession, key: str, value: Any) -> None:
    """写入角色指针前的目标校验：空值允许（清空 → 回落 .env），非空必须是现存的行。"""

    role = role_of_pointer_key(key)
    if role is None:
        return
    target = role_pointer_target(value)
    if target is None:
        return
    if await model_config_repository.get_by_id(db, target) is not None:
        return
    raise AppError(ErrorCode.PARAM_ERROR, MSG_UNKNOWN_TARGET.format(value=target, key=key))


@dataclass(frozen=True)
class ConfigRowView:
    """列表里的一行：配置快照 + 它现在被哪些角色引用。"""

    spec: ModelConfigSpec
    roles: tuple[str, ...]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class RoleBindingView:
    """一个模型角色的完整绑定视图。"""

    name: str
    builtin: bool
    config_id: str
    config_label: str
    provider: str
    model: str
    scenes: tuple[str, ...]


@dataclass(frozen=True)
class SceneRouteView:
    """一个业务场景的路由视图（含实际生效模型预览）。"""

    scene: str
    label: str
    description: str
    role: str
    effective_role: str
    config_id: str
    config_label: str
    provider: str
    model: str


@dataclass(frozen=True)
class GovernanceStateView:
    """模型治理页一次加载所需的全部三层视图。"""

    configs: list[ConfigRowView]
    roles: list[str]
    role_bindings: list[RoleBindingView]
    scenes: list[SceneRouteView]


@dataclass(frozen=True)
class ConfigPatchResult:
    """一次改配置的产物：改前 / 改后同一形状（``api_key`` 已打码）与真变了的字段。"""

    config_id: str
    before: dict[str, Any]
    after: dict[str, Any]
    changed: tuple[str, ...]


async def list_governance_state(db: AsyncSession) -> GovernanceStateView:
    """一次读取组装三层模型治理视图：凭证池 + 模型角色 + 业务场景路由。"""

    setting_rows = await runtime_setting_repository.list_all_async(db)
    ordered_roles, pointers, scene_routes = _role_state_of(setting_rows)
    config_rows = await model_config_repository.list_all(db)
    specs_by_id = {row.id: spec_of(row) for row in config_rows}

    referenced_by: dict[str, list[str]] = {}
    for role in ordered_roles:
        target = pointers.get(role)
        if target is not None:
            referenced_by.setdefault(target, []).append(role)

    configs: list[ConfigRowView] = [
        ConfigRowView(
            spec=spec_of(row),
            roles=tuple(referenced_by.get(row.id, ())),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in config_rows
    ]

    scenes_by_role: dict[str, list[str]] = {}
    scene_views: list[SceneRouteView] = []
    known_roles = set(ordered_roles)
    for spec in MODEL_SCENES:
        explicit_role = scene_routes.get(spec.key, "")
        if explicit_role and explicit_role not in known_roles:
            explicit_role = ""
        effective_role = explicit_role or MODEL_DEFAULT
        if explicit_role:
            scenes_by_role.setdefault(explicit_role, []).append(spec.key)
        target_id = pointers.get(effective_role, "")
        target_spec = specs_by_id.get(target_id)
        scene_views.append(
            SceneRouteView(
                scene=spec.key,
                label=spec.label,
                description=spec.description,
                role=explicit_role,
                effective_role=effective_role,
                config_id=target_spec.id if target_spec else "",
                config_label=target_spec.label if target_spec else "",
                provider=target_spec.provider if target_spec else "",
                model=target_spec.model if target_spec else "",
            )
        )

    role_bindings: list[RoleBindingView] = []
    for role in ordered_roles:
        target_id = pointers.get(role, "")
        target_spec = specs_by_id.get(target_id)
        role_bindings.append(
            RoleBindingView(
                name=role,
                builtin=(role == MODEL_DEFAULT),
                config_id=target_spec.id if target_spec else "",
                config_label=target_spec.label if target_spec else "",
                provider=target_spec.provider if target_spec else "",
                model=target_spec.model if target_spec else "",
                scenes=tuple(scenes_by_role.get(role, ())),
            )
        )

    return GovernanceStateView(
        configs=configs,
        roles=ordered_roles,
        role_bindings=role_bindings,
        scenes=scene_views,
    )


async def list_configs(db: AsyncSession) -> list[ConfigRowView]:
    """全部配置行 + 各自被哪个角色引用。"""

    return (await list_governance_state(db)).configs


async def create_role(
    db: AsyncSession,
    *,
    actor: Any,
    name: str,
    config_id: str = "",
) -> RoleBindingView:
    """新增自定义模型角色；若 config_id 非空则校验目标配置存在。"""

    role = ensure_role_name(name)
    setting_rows = await runtime_setting_repository.list_all_async(db)
    ordered_roles, _, _ = _role_state_of(setting_rows)
    if role in ordered_roles:
        raise AppError(ErrorCode.PARAM_ERROR, MSG_ROLE_EXISTS.format(role=role))

    key = role_pointer_key(role)
    cleaned_target = (config_id or "").strip()
    await ensure_pointer_target(db, key, cleaned_target)
    await runtime_setting_repository.upsert(
        db,
        key=key,
        value=cleaned_target,
        updated_by=getattr(actor, "username", "admin"),
        updated_at=now(),
    )
    await append_audit(
        db,
        actor=actor,
        action=ACTION_ROLE_CREATE,
        target=f"{AUDIT_ROLE_TARGET_PREFIX}{role}",
        before=None,
        after={"role": role, "config_id": cleaned_target},
    )
    state = await list_governance_state(db)
    return next(item for item in state.role_bindings if item.name == role)


async def update_role(
    db: AsyncSession,
    *,
    actor: Any,
    name: str,
    config_id: str = "",
) -> RoleBindingView:
    """修改已有模型角色（含 default）指向的模型配置；空串表示回落 .env。"""

    role = ensure_role_name(name)
    setting_rows = await runtime_setting_repository.list_all_async(db)
    ordered_roles, pointers, _ = _role_state_of(setting_rows)
    if role not in ordered_roles:
        raise AppError(ErrorCode.NOT_FOUND, MSG_ROLE_NOT_FOUND.format(role=role))

    key = role_pointer_key(role)
    cleaned_target = (config_id or "").strip()
    await ensure_pointer_target(db, key, cleaned_target)
    before_target = pointers.get(role, "")
    await runtime_setting_repository.upsert(
        db,
        key=key,
        value=cleaned_target,
        updated_by=getattr(actor, "username", "admin"),
        updated_at=now(),
    )
    await append_audit(
        db,
        actor=actor,
        action=ACTION_ROLE_PATCH,
        target=f"{AUDIT_ROLE_TARGET_PREFIX}{role}",
        before={"role": role, "config_id": before_target},
        after={"role": role, "config_id": cleaned_target},
    )
    state = await list_governance_state(db)
    return next(item for item in state.role_bindings if item.name == role)


async def delete_role(db: AsyncSession, *, actor: Any, name: str) -> str:
    """删除自定义模型角色；内置 default 与仍被场景引用的角色不可删。"""

    role = ensure_role_name(name)
    if role == MODEL_DEFAULT:
        raise AppError(ErrorCode.PARAM_ERROR, MSG_BUILTIN_ROLE_DELETE)

    setting_rows = await runtime_setting_repository.list_all_async(db)
    ordered_roles, pointers, scene_routes = _role_state_of(setting_rows)
    if role not in ordered_roles:
        raise AppError(ErrorCode.NOT_FOUND, MSG_ROLE_NOT_FOUND.format(role=role))

    referencing_scenes = [scene for scene, target in scene_routes.items() if target == role]
    if referencing_scenes:
        raise AppError(
            ErrorCode.PARAM_ERROR,
            MSG_ROLE_REFERENCED.format(role=role, scenes="、".join(sorted(referencing_scenes))),
        )

    await runtime_setting_repository.delete_by_key(db, role_pointer_key(role))
    await append_audit(
        db,
        actor=actor,
        action=ACTION_ROLE_DELETE,
        target=f"{AUDIT_ROLE_TARGET_PREFIX}{role}",
        before={"role": role, "config_id": pointers.get(role, "")},
        after=None,
    )
    return role


async def update_scene_routes(
    db: AsyncSession,
    *,
    actor: Any,
    routes: dict[str, str],
) -> tuple[list[SceneRouteView], list[str]]:
    """批量更新业务场景路由；空串表示跟随 default。"""

    setting_rows = await runtime_setting_repository.list_all_async(db)
    ordered_roles, _, current_routes = _role_state_of(setting_rows)
    known_roles = set(ordered_roles)

    changed: list[str] = []
    before_snapshot: dict[str, str] = {}
    after_snapshot: dict[str, str] = {}
    ts = now()
    actor_name = getattr(actor, "username", "admin")

    for raw_scene, raw_role in routes.items():
        scene = ensure_scene(raw_scene)
        cleaned_role = (raw_role or "").strip()
        if cleaned_role and cleaned_role not in known_roles:
            raise AppError(ErrorCode.PARAM_ERROR, MSG_ROLE_NOT_FOUND.format(role=cleaned_role))
        prev_role = current_routes.get(scene, "")
        if prev_role == cleaned_role:
            continue
        changed.append(scene)
        before_snapshot[scene] = prev_role
        after_snapshot[scene] = cleaned_role
        await runtime_setting_repository.upsert(
            db,
            key=scene_route_key(scene),
            value=cleaned_role,
            updated_by=actor_name,
            updated_at=ts,
        )

    if changed:
        await append_audit(
            db,
            actor=actor,
            action=ACTION_ROUTING_UPDATE,
            target=AUDIT_ROUTING_TARGET,
            before=before_snapshot,
            after=after_snapshot,
        )

    state = await list_governance_state(db)
    return state.scenes, sorted(changed)


# ───────────────────────────────────────────────────────────── 字段校验（写入唯一入口）


#: 字段名 → 最大长度。与迁移里的列宽逐个相等：先在这里判，才不会有「保存成功」却撞
#: 数据库 ``DataError`` 的 500。长度超限是**参数非法**（``20015``），不是 422——它是
#: 人填错的一个值，不是请求体结构错。
_FIELD_MAX_LENGTH: Final[dict[str, int]] = {
    "label": 128,
    "provider": 32,
    "base_url": 255,
    "model": 128,
    "api_key": 255,
}

#: 不允许为空串的字段：供应商、模型名、备注名。``base_url`` 为空是合法缺省（用供应商
#: 默认地址），``api_key`` 为空也是合法状态（这条接入还没填 Key，装配时退回空实现）。
_REQUIRED_TEXT: Final[tuple[str, ...]] = ("label", "provider", "model")


def _normalize_provider(value: str) -> str:
    """供应商名规范化 + 注册表校验；返回小写后的名字（存库的是它，不是原始输入）。

    大小写与空白不算拼错（``DeepSeek `` 与 ``deepseek`` 是同一家）——但**不属于**
    ``LLM_VENDORS`` 的值一律拒绝：出厂预设只是可选清单，装配知识按名字索引（见
    ``app/core/llm_vendors.py``），拼错的后果是保存成功、第一次调用才 KeyError（与
    ``LLM_PROVIDER`` 的启动期校验同一条理由，只是这里改不动进程，只能拒在写入那一刻）。
    """

    normalized = value.strip().lower()
    if normalized not in LLM_VENDORS:
        raise AppError(
            ErrorCode.PARAM_ERROR,
            MSG_UNKNOWN_VENDOR.format(value=value, vendors=LLM_VENDORS),
        )
    return normalized


def _validated_fields(values: dict[str, Any]) -> dict[str, Any]:
    """逐字段校验这次要写的值；**任意一个不合格就整批不写**（``20015``）。

    返回规范化后的值：``provider`` 转小写，其余去掉首尾空白。校验与规范化必须一起做——
    只校验不规范化，库里会留下 ``"DeepSeek"`` 与 ``"deepseek"`` 两种写法，而工厂按小写
    索引，前者等于一条坏配置。
    """

    normalized: dict[str, Any] = {}
    for key, value in values.items():
        if key not in _FIELD_MAX_LENGTH:
            raise AppError(ErrorCode.PARAM_ERROR, f"未知字段：{key}")
        if not isinstance(value, str):
            raise AppError(ErrorCode.PARAM_ERROR, f"{key} 必须是字符串")
        cleaned = value.strip()
        if key in _REQUIRED_TEXT and not cleaned:
            raise AppError(ErrorCode.PARAM_ERROR, f"{key} 不能为空")
        if len(cleaned) > _FIELD_MAX_LENGTH[key]:
            raise AppError(
                ErrorCode.PARAM_ERROR,
                f"{key} 最长 {_FIELD_MAX_LENGTH[key]} 个字符（当前 {len(cleaned)}）",
            )
        normalized[key] = _normalize_provider(cleaned) if key == "provider" else cleaned
    return normalized


async def _config_of(db: AsyncSession, config_id: str) -> ModelConfig:
    """按 id 找一行；不存在 → ``20016``。

    **没有「跨租户」这一分支**：这张表不属于任何租户，所以「不存在」是唯一一种找不到
    的理由（与账户/套餐之外的平台级资源同一个口径）。
    """

    row = await model_config_repository.get_by_id(db, config_id)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, f"model config not found: {config_id}")
    return row


# ───────────────────────────────────────────────────────────────────────── 写入


async def create_config(
    db: AsyncSession,
    *,
    actor: Any,
    label: str,
    provider: str,
    base_url: str,
    model: str,
    api_key: str,
) -> ConfigRowView:
    """新增一条模型接入：校验 → 落库 → 审计（同一事务）。

    三条必须字段（label / provider / model）非空且 provider 属于注册表；``base_url``
    与 ``api_key`` 允许空（前者表示用默认地址，后者表示还没填 Key）。
    """

    values = _validated_fields(
        {
            "label": label,
            "provider": provider,
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
        }
    )
    stamp = now()
    row = ModelConfig(
        id=new_id(),
        label=values["label"],
        provider=values["provider"],
        base_url=values["base_url"],
        model=values["model"],
        api_key=values["api_key"],
        created_at=stamp,
        updated_at=stamp,
    )
    await model_config_repository.create(db, row)
    spec = spec_of(row)
    await append_audit(
        db,
        actor=actor,
        action=ACTION_CREATE,
        target=f"{AUDIT_TARGET_PREFIX}{row.id}",
        before=None,
        after=_masked_snapshot(spec),
    )
    return ConfigRowView(spec=spec, roles=(), created_at=row.created_at, updated_at=row.updated_at)


async def patch_config(
    db: AsyncSession, *, actor: Any, config_id: str, changes: dict[str, Any]
) -> ConfigPatchResult:
    """部分更新一条配置：只改给出的字段，其余保持原值（``api_key`` 也走这条）。

    审计的前后快照是**整行**（打码后）而不是只给 changed：管理员看账本时要能回答「这次
    之后这条配置长什么样」，而两份「只有被改字段」的 diff 拼不出那一行。
    """

    row = await _config_of(db, config_id)
    if not changes:
        raise AppError(ErrorCode.PARAM_ERROR, "no fields to change")
    values = _validated_fields(changes)
    before = _masked_snapshot(spec_of(row))
    changed: list[str] = []
    for key, value in values.items():
        if getattr(row, key) != value:
            changed.append(key)
        setattr(row, key, value)
    if changed:
        row.updated_at = now()
    after = _masked_snapshot(spec_of(row))
    await append_audit(
        db,
        actor=actor,
        action=ACTION_PATCH,
        target=f"{AUDIT_TARGET_PREFIX}{config_id}",
        before=before if changed else None,
        after=after if changed else None,
    )
    return ConfigPatchResult(
        config_id=config_id, before=before, after=after, changed=tuple(sorted(changed))
    )


async def delete_config(db: AsyncSession, *, actor: Any, config_id: str) -> str:
    """删一条配置。**被任一角色指向时拒绝**（``20015``），先改指向。

    为什么不做成「删掉配置、顺手把指向清空」：那会在一次点击里同时改两处平台级配置，
    而管理员看到的只是「删掉了一条」。先拒绝并给出下一步，让「换指向」成为一次显式操作。
    """

    row = await _config_of(db, config_id)
    roles = await roles_referencing(db, config_id)
    if roles:
        raise AppError(ErrorCode.PARAM_ERROR, MSG_REFERENCED.format(roles="/".join(roles)))
    before = _masked_snapshot(spec_of(row))
    await db.delete(row)
    await append_audit(
        db,
        actor=actor,
        action=ACTION_DELETE,
        target=f"{AUDIT_TARGET_PREFIX}{config_id}",
        before=before,
        after=None,
    )
    return config_id


async def reveal_secret(db: AsyncSession, *, actor: Any, config_id: str) -> str:
    """显示一次明文（``api_key``），**每次都写一条审计**。

    明文只在响应体里出现这一次，不回写任何表；审计快照里仍然打码——它是「谁、什么时候
    看了哪一条的明文」，不是明文本身（审计列表是管理员都能读的一页）。
    """

    row = await _config_of(db, config_id)
    await append_audit(
        db,
        actor=actor,
        action=ACTION_REVEAL,
        target=f"{AUDIT_TARGET_PREFIX}{config_id}",
        before=None,
        after={
            "id": config_id,
            "label": row.label,
            "api_key": mask_secret(row.api_key or ""),
        },
    )
    return row.api_key or ""


# ───────────────────────────────────────────────────────── 运行时解析（装配点入口）


async def resolve_role_config(role: str, db: AsyncSession | None = None) -> ModelConfigSpec | None:
    """角色或场景（``scene:<key>``）→ 它现在该用的那一条配置；``None`` 表示回落 ``.env``。

    支持两种输入：
    - 角色名（如 ``default`` / ``fast``）：直查 ``model.role.<role>``；
    - 场景查找键（如 ``scene:query_rewrite``）：先查 ``model.scene.<scene>`` 得到目标角色
      （未配置或角色不存在时回落 ``default``），再查对应角色指针。
    """

    session = _session_of(db)
    try:
        try:
            setting_rows = await runtime_setting_repository.list_all_async(session)
            ordered_roles, pointers, scene_routes = _role_state_of(setting_rows)
            if role.startswith(SCENE_LOOKUP_PREFIX):
                scene_key = role[len(SCENE_LOOKUP_PREFIX) :]
                routed_role = scene_routes.get(scene_key, "")
                effective_role = routed_role if routed_role in ordered_roles else MODEL_DEFAULT
            else:
                effective_role = role
            pointer = pointers.get(effective_role)
            if pointer is None:
                return None
            row = await model_config_repository.get_by_id(session, pointer)
        except Exception as exc:  # noqa: BLE001 —— 读不到就回落 .env，绝不在请求路径上炸
            logger.warning(
                "model role pointer read failed; falling back to .env",
                role=role,
                error=str(exc),
            )
            return None
        if row is None:
            logger.warning(
                "model role points at a missing model config; falling back to .env",
                role=role,
                model_config_id=pointer,
            )
            return None
        return spec_of(row)
    finally:
        await _close_if_temporary(session, db)


async def role_endpoint(role: str) -> RoleEndpoint | None:
    """``resolve_role_config`` 的适配器：服务层形状 → Provider 层的 ``RoleEndpoint``。

    这是**唯一**的翻译点，也是 ``app/main.py`` 与 Hatchet Worker 注入给
    :func:`app.providers.llm.set_role_resolver` 的那个函数。放在服务层而不是 Provider 里：
    Provider 不认识 ``ModelConfigSpec``（``app/providers/**`` 不许 import ``app.services``，
    #82 修复的层向倒置），而服务层认识 Provider 的类型是正当的方向。

    **协程**（票 #137）：Provider 工厂 ``await`` 它，而它 ``await`` 一次 ``AsyncSession``
    读库——事件循环上因此不再有同步会话读。

    适配是纯字段搬运（provider / base_url / model / api_key + 日志用的 id），没有任何判定：
    指针为空、行已消失、库读不到都由 :func:`resolve_role_config` 统一折成 ``None``。
    """

    from app.providers.llm import RoleEndpoint

    spec = await resolve_role_config(role)
    if spec is None:
        return None
    return RoleEndpoint(
        provider=spec.provider,
        base_url=spec.base_url,
        model=spec.model,
        api_key=spec.api_key,
        config_id=spec.id,
    )
