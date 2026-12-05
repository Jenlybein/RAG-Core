"""模型角色与业务场景路由的词汇表，以及它们在 ``runtime_settings`` 里的键名。

三层模型治理结构：
1. **模型凭证池**（``model_configs``）：供应商、地址、模型 ID、API Key；
2. **模型角色**（``model.role.<name>``）：内置不可删除的 ``default``，以及管理员按需增删改的
   自定义角色（如 ``fast`` / ``strong`` / ``judge``），多个角色可指向同一条模型配置；
3. **业务场景路由**（``model.scene.<scene>``）：各业务端点（改写、分解、受控 Research、
   RAGAS 语义评测）指向哪个角色；未配置时自动回落 ``default``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from app.core.exceptions import AppError, ErrorCode

MODEL_DEFAULT: Final[str] = "default"

#: 内置默认角色（始终存在且不可删除）。动态自定义角色持久化在 ``runtime_settings``。
MODEL_ROLES: Final[tuple[str, ...]] = (MODEL_DEFAULT,)

POINTER_KEY_PREFIX: Final[str] = "model.role."
SCENE_KEY_PREFIX: Final[str] = "model.scene."
SCENE_LOOKUP_PREFIX: Final[str] = "scene:"

#: 合法角色名：小写字母开头，后跟 0~31 位小写字母/数字/下划线/短横线。
ROLE_NAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


@dataclass(frozen=True, slots=True)
class ModelSceneSpec:
    """一个可独立路由模型角色的业务场景。"""

    key: str
    label: str
    description: str


MODEL_SCENES: Final[tuple[ModelSceneSpec, ...]] = (
    ModelSceneSpec(
        key="query_rewrite",
        label="查询改写",
        description="/rag/rewrite 意图门禁与查询规范化改写",
    ),
    ModelSceneSpec(
        key="query_decompose",
        label="问题分解",
        description="/rag/decompose 复杂问题拆解为多条子查询",
    ),
    ModelSceneSpec(
        key="research",
        label="受控 Research",
        description="/rag/research 多跳规划、缺口判定与引用综合",
    ),
    ModelSceneSpec(
        key="ragas_eval",
        label="RAGAS 语义评测",
        description="评测中心离线参考回答生成与四维语义裁判",
    ),
)

MODEL_SCENE_KEYS: Final[tuple[str, ...]] = tuple(item.key for item in MODEL_SCENES)
_MODEL_SCENE_SET: Final[frozenset[str]] = frozenset(MODEL_SCENE_KEYS)


def is_valid_role_name(role: str) -> bool:
    """判断角色名是否满足命名规范。"""

    return isinstance(role, str) and bool(ROLE_NAME_PATTERN.match(role))


def ensure_role_name(role: str) -> str:
    """校验角色名格式；不合法立刻抛参数错误。"""

    cleaned = role.strip() if isinstance(role, str) else ""
    if not is_valid_role_name(cleaned):
        raise AppError(
            ErrorCode.PARAM_ERROR,
            f"模型角色名不合法：{role!r}（需以小写字母开头，仅含小写字母、数字、下划线或短横线，长度 1~32）",
        )
    return cleaned


def ensure_scene(scene: str) -> str:
    """校验业务场景名是否在受控注册表内。"""

    cleaned = scene.strip() if isinstance(scene, str) else ""
    if cleaned not in _MODEL_SCENE_SET:
        raise AppError(
            ErrorCode.PARAM_ERROR,
            f"未知业务场景：{scene!r}，只支持 {MODEL_SCENE_KEYS}",
        )
    return cleaned


def role_pointer_key(role: str) -> str:
    """角色 → 它在 ``runtime_settings`` 里的指针键名（如 ``model.role.default``）。"""

    if not is_valid_role_name(role):
        raise ValueError(f"非法模型角色名 {role!r}")
    return f"{POINTER_KEY_PREFIX}{role}"


def role_of_pointer_key(key: str) -> str | None:
    """指针键名 → 角色；不是合法角色指针键时返回 ``None``。"""

    if not key.startswith(POINTER_KEY_PREFIX):
        return None
    role = key[len(POINTER_KEY_PREFIX) :]
    return role if is_valid_role_name(role) else None


def scene_route_key(scene: str) -> str:
    """业务场景 → 它在 ``runtime_settings`` 里的路由键名（如 ``model.scene.query_rewrite``）。"""

    if scene not in _MODEL_SCENE_SET:
        raise ValueError(f"未知业务场景 {scene!r}，只支持 {MODEL_SCENE_KEYS}")
    return f"{SCENE_KEY_PREFIX}{scene}"


def scene_of_route_key(key: str) -> str | None:
    """路由键名 → 业务场景名；不是合法场景路由键时返回 ``None``。"""

    if not key.startswith(SCENE_KEY_PREFIX):
        return None
    scene = key[len(SCENE_KEY_PREFIX) :]
    return scene if scene in _MODEL_SCENE_SET else None


def role_pointer_target(value: object) -> str | None:
    """指针值 → 目标 id/角色名；空字符串 / ``None`` / 非字符串都表示「未指向」。"""

    if not isinstance(value, str):
        return None
    return value.strip() or None


def ensure_role(role: str) -> str:
    """兼容旧调用点：校验角色名格式。"""

    return ensure_role_name(role)


__all__ = [
    "MODEL_DEFAULT",
    "MODEL_ROLES",
    "MODEL_SCENES",
    "MODEL_SCENE_KEYS",
    "ModelSceneSpec",
    "POINTER_KEY_PREFIX",
    "ROLE_NAME_PATTERN",
    "SCENE_KEY_PREFIX",
    "SCENE_LOOKUP_PREFIX",
    "ensure_role",
    "ensure_role_name",
    "ensure_scene",
    "is_valid_role_name",
    "role_of_pointer_key",
    "role_pointer_key",
    "role_pointer_target",
    "scene_of_route_key",
    "scene_route_key",
]
