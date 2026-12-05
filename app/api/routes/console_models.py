"""多模型配置的 HTTP 接口（``/console/model-configs``，票 #94）。

这一层只做「取参数、调服务、拼响应」：字段校验、供应商注册表比对、被引用判定、审计与
事务全在 :mod:`app.services.model_config_service`。路由里出现 ``if provider not in ...``
的那一刻，下一个入口（CLI / 脚本）就得再写一遍同样的规则。

**为什么六条接口都只给管理员（admin-only）**：

``model_configs`` 是**平台级、无租户归属**的资源。一条配置里有「所有租户的下一次检索
用哪家的模型、用哪把凭证」——让任意一个租户账号能增删它，等于让它把别人的模型调用
换掉或删掉，这是跨租户越权而不是权限粒度问题。理由与配置中台（#93）逐字同源，长论证
写在 ``app/api/routes/console_settings.py`` 的模块文档里，这里只引用不再重复。

写操作一律 ``require_console_admin_write``（它已含管理员角色与防跨站头，缺头 → ``20011``）。
**显示原文是读操作**：它只是把库里那一行读出来给人看一眼，路由用 ``get_console_admin``
（与列表读接口同一条门）；但服务层每次都会写一条 ``model.reveal`` 审计——**读一个敏感值
留痕是合理的**，这不改变「写操作才要防跨站头」这条边界。

默认不新增「重排模型」这一项：重排一期包着 ``LLMProvider``（ADR-0002），**跟随 fast**。
面板与文档都写这一句，否则用户会去找一个不存在的下拉。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.console_deps import get_console_admin, require_console_admin_write
from app.core.console_auth import ConsoleIdentity
from app.db.async_session import get_async_db, get_async_transaction
from app.db.transaction import AsyncTransaction
from app.schemas.common import ApiResponse, ok
from app.schemas.console_models import (
    ModelConfigCreateRequest,
    ModelConfigData,
    ModelConfigDeleteData,
    ModelConfigListData,
    ModelConfigPatchData,
    ModelConfigPatchRequest,
    ModelConfigSecretData,
    ModelRoleBindingData,
    ModelRoleCreateRequest,
    ModelRoleDeleteData,
    ModelRolePatchRequest,
    ModelSceneRouteData,
    ModelSceneRoutingData,
    ModelSceneRoutingUpdateRequest,
)
from app.services import model_config_service
from app.services.model_config_service import (
    ConfigPatchResult,
    ConfigRowView,
    RoleBindingView,
    SceneRouteView,
)
from app.utils.id_generator import mask_secret

router = APIRouter(prefix="/console", tags=["console"])


def _row_data(row: ConfigRowView) -> ModelConfigData:
    """内部视图 → 响应行：逐字段点名，``api_key`` 从服务层拿到的就是 masked 形态。"""

    return ModelConfigData(
        id=row.spec.id,
        label=row.spec.label,
        provider=row.spec.provider,
        base_url=row.spec.base_url,
        model=row.spec.model,
        api_key=mask_secret(row.spec.api_key),
        roles=list(row.roles),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _patch_data(result: ConfigPatchResult) -> ModelConfigPatchData:
    return ModelConfigPatchData(
        id=result.config_id,
        before=result.before,
        after=result.after,
        changed=list(result.changed),
    )


def _role_binding_data(view: RoleBindingView) -> ModelRoleBindingData:
    return ModelRoleBindingData(
        name=view.name,
        builtin=view.builtin,
        config_id=view.config_id,
        config_label=view.config_label,
        provider=view.provider,
        model=view.model,
        scenes=list(view.scenes),
    )


def _scene_route_data(view: SceneRouteView) -> ModelSceneRouteData:
    return ModelSceneRouteData(
        scene=view.scene,
        label=view.label,
        description=view.description,
        role=view.role,
        effective_role=view.effective_role,
        config_id=view.config_id,
        config_label=view.config_label,
        provider=view.provider,
        model=view.model,
    )


@router.get(
    "/model-configs",
    response_model=ApiResponse[ModelConfigListData],
    summary="全部模型接入、模型角色与业务场景路由（Key 永远 masked）",
)
async def list_model_configs(
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
) -> ApiResponse[ModelConfigListData]:
    """列表。``api_key`` 在响应里永远是 ``sk-…abcd``；明文只从 ``/{id}/secret`` 出一次。"""

    state = await model_config_service.list_governance_state(db)
    return ok(
        ModelConfigListData(
            items=[_row_data(row) for row in state.configs],
            roles=list(state.roles),
            role_bindings=[_role_binding_data(item) for item in state.role_bindings],
            scenes=[_scene_route_data(item) for item in state.scenes],
        )
    )


@router.post(
    "/model-configs",
    response_model=ApiResponse[ModelConfigData],
    summary="新增一条模型接入（供应商来自预设注册表，端点与模型名可自定义）",
)
async def create_model_config(
    payload: ModelConfigCreateRequest,
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[ModelConfigData]:
    """新增：``label`` / ``provider`` / ``model`` 非空且 ``provider`` 属于注册表，
    否则 ``20015``（一条都不写）。写入同时留一条 ``model.create`` 审计。"""

    created = await model_config_service.create_config(
        db,
        actor=identity,
        label=payload.label,
        provider=payload.provider,
        base_url=payload.base_url,
        model=payload.model,
        api_key=payload.api_key,
    )
    return ok(_row_data(created))


@router.patch(
    "/model-configs/{config_id}",
    response_model=ApiResponse[ModelConfigPatchData],
    summary="改一条模型接入（部分更新，改完下一次调用即生效）",
)
async def patch_model_config(
    config_id: str,
    payload: ModelConfigPatchRequest,
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[ModelConfigPatchData]:
    """部分更新；校验规则与新增同一套（供应商注册表 / 非空 / 长度）。"""

    result = await model_config_service.patch_config(
        db, actor=identity, config_id=config_id, changes=payload.provided()
    )
    return ok(_patch_data(result))


@router.delete(
    "/model-configs/{config_id}",
    response_model=ApiResponse[ModelConfigDeleteData],
    summary="删一条模型接入（被 default 角色指向时拒绝）",
)
async def delete_model_config(
    config_id: str,
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[ModelConfigDeleteData]:
    """删一条配置。仍被任一角色指向 → ``20015``，先改指向（见服务层的同一条判定）。"""

    deleted = await model_config_service.delete_config(db, actor=identity, config_id=config_id)
    return ok(ModelConfigDeleteData(id=deleted, deleted=True))


@router.get(
    "/model-configs/{config_id}/secret",
    response_model=ApiResponse[ModelConfigSecretData],
    summary="显示一次明文 Key（每次调用写一条审计）",
)
async def reveal_model_config_secret(
    config_id: str,
    identity: ConsoleIdentity = Depends(get_console_admin),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[ModelConfigSecretData]:
    """返回一次明文。**读门**（管理员即可，不查防跨站头）；后端每次都记账（``model.reveal``）。

    二次确认由前端负责：服务端能保证的是「每一次看都留痕」，不是「每次看都要点两下」。
    """

    plaintext = await model_config_service.reveal_secret(db, actor=identity, config_id=config_id)
    return ok(ModelConfigSecretData(id=config_id, api_key=plaintext))


@router.post(
    "/model-roles",
    response_model=ApiResponse[ModelRoleBindingData],
    summary="新增自定义模型角色（可指向已有模型配置或留空回落 .env）",
)
async def create_model_role(
    payload: ModelRoleCreateRequest,
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[ModelRoleBindingData]:
    binding = await model_config_service.create_role(
        db, actor=identity, name=payload.name, config_id=payload.config_id
    )
    return ok(_role_binding_data(binding))


@router.patch(
    "/model-roles/{role_name}",
    response_model=ApiResponse[ModelRoleBindingData],
    summary="修改模型角色指向的模型配置（立即热生效）",
)
async def patch_model_role(
    role_name: str,
    payload: ModelRolePatchRequest,
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[ModelRoleBindingData]:
    binding = await model_config_service.update_role(
        db, actor=identity, name=role_name, config_id=payload.config_id
    )
    return ok(_role_binding_data(binding))


@router.delete(
    "/model-roles/{role_name}",
    response_model=ApiResponse[ModelRoleDeleteData],
    summary="删除自定义模型角色（内置 default 与被场景引用的角色不可删）",
)
async def delete_model_role(
    role_name: str,
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[ModelRoleDeleteData]:
    deleted = await model_config_service.delete_role(db, actor=identity, name=role_name)
    return ok(ModelRoleDeleteData(name=deleted, deleted=True))


@router.put(
    "/model-routing",
    response_model=ApiResponse[ModelSceneRoutingData],
    summary="批量更新业务场景路由（未配置的场景自动回落 default，热生效）",
)
async def update_model_routing(
    payload: ModelSceneRoutingUpdateRequest,
    identity: ConsoleIdentity = Depends(require_console_admin_write),
    db: AsyncSession = Depends(get_async_db),
    tx: AsyncTransaction = Depends(get_async_transaction),
) -> ApiResponse[ModelSceneRoutingData]:
    scenes, changed = await model_config_service.update_scene_routes(
        db, actor=identity, routes=payload.routes
    )
    return ok(
        ModelSceneRoutingData(
            scenes=[_scene_route_data(item) for item in scenes],
            changed=changed,
        )
    )
