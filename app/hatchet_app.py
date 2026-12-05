"""Hatchet 客户端与单 Worker 注册入口（#293 / #294）。

本模块承担单 Worker 原生异步调度的四项职责：

1. **离线安全的 Hatchet 客户端装配**：``HATCHET_CLIENT_TOKEN``（及可选的
   ``HATCHET_CLIENT_TOKEN_FILE``）均为空时使用本地离线占位 JWT
   构造 ``ClientConfig``（``Hatchet.__init__`` 仅本地解析 JWT 声明、不发网络请求），确保
   FastAPI 导入、任务模块声明与离线单元测试在无 Hatchet 引擎时绝不崩溃；真实启动 Worker
   时由 :func:`require_live_token` 强制拦截空凭据。
2. **启动前词表 Fail-Fast**：:func:`build_worker` 与 :func:`run_worker` 在向 Hatchet 注册
   任务前强制调用 ``tokenizer.verify_ready()``，避免缺失词表资产拖到第一篇文档才报业务失败。
3. **单 Worker 统一注册四类任务**：:func:`collect_workflows` 惰性导入四个任务模块（文档索引、
   阶梯评测、语义旁证、定时清扫），统一挂载至单一原生 ``asyncio`` Worker。
4. **优雅停机确定性释放**：通过 Hatchet 原生 ``lifespan`` 异步生成器，在所有在途任务排空后、
   Worker 事件循环关闭前确定性释放异步数据库引擎（``async_engine.dispose()``）与进程级 HTTP
   客户端（``aclose_http_client()``）。
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
import importlib
import json
from pathlib import Path
import signal
import sys
import threading
from collections.abc import AsyncGenerator, Callable, Iterator, Sequence
from typing import Any, Literal, cast

import structlog
from hatchet_sdk import ClientConfig, ClientTLSConfig, Hatchet, Worker
from hatchet_sdk.runnables.workflow import BaseWorkflow
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings, settings
from app.core.http_clients import aclose_http_client
from app.utils import tokenizer

logger = structlog.get_logger(__name__)

#: 单 Worker 名称：全系统仅部署这一种 Worker 进程，承担四类后台任务。
WORKER_NAME = "rag-center-worker"

#: 全部四类后台任务的注册清单（模块路径, 导出的 Hatchet Standalone/Workflow 属性名）。
TASK_SPECS: tuple[tuple[str, str], ...] = (
    ("app.tasks.indexing", "index_document_task"),
    ("app.tasks.eval_tasks", "run_eval_task"),
    ("app.tasks.side_evidence", "run_side_evidence_task"),
    ("app.tasks.index_sweeper", "index_sweeper_task"),
)

#: 任务模块元组（供启动与结构守卫测试断言）。
TASK_MODULES: tuple[str, ...] = tuple(module_path for module_path, _ in TASK_SPECS)

_TLSStrategy = Literal["tls", "mtls", "none"]


def _build_offline_placeholder_token() -> str:
    """构造仅供离线导入与单元测试使用的本地占位 JWT（绝不可用于连接真实引擎）。"""

    header = (
        base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        .rstrip(b"=")
        .decode()
    )
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "sub": "00000000-0000-0000-0000-000000000000",
                    "server_url": "http://localhost:8888",
                    "grpc_broadcast_address": "localhost:7077",
                }
            ).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    signature = base64.urlsafe_b64encode(b"offline-placeholder").rstrip(b"=").decode()
    return f"{header}.{payload}.{signature}"


_OFFLINE_PLACEHOLDER_TOKEN = _build_offline_placeholder_token()

_hatchet_lock = threading.Lock()
_hatchet_client: Hatchet | None = None


def resolve_client_token(cfg: Settings | None = None) -> str:
    """解析真实 Hatchet API Token：优先 ``HATCHET_CLIENT_TOKEN``，为空时读取 ``HATCHET_CLIENT_TOKEN_FILE``。"""

    active = cfg or settings
    direct = active.HATCHET_CLIENT_TOKEN.strip()
    if direct:
        return direct

    token_file = active.HATCHET_CLIENT_TOKEN_FILE.strip()
    if not token_file:
        return ""

    path = Path(token_file)
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8").strip()


def has_live_token(cfg: Settings | None = None) -> bool:
    """是否已配置真实 ``HATCHET_CLIENT_TOKEN`` 或有效 Token 文件（离线单测环境下为 ``False``）。"""

    return bool(resolve_client_token(cfg))


def require_live_token(cfg: Settings | None = None) -> str:
    """要求配置真实 ``HATCHET_CLIENT_TOKEN`` 或有效 Token 文件，缺失时立即 Fail-Fast。"""

    token = resolve_client_token(cfg)
    if not token:
        raise RuntimeError(
            "HATCHET_CLIENT_TOKEN 未配置（且 HATCHET_CLIENT_TOKEN_FILE 无可用凭据）："
            "启动 Hatchet Worker 前必须提供有效的 API Token。"
        )
    return token


def build_client_config(cfg: Settings | None = None) -> ClientConfig:
    """按运行时配置构造 ``ClientConfig``；未配 token 时安全回落至离线占位凭据。"""

    active = cfg or settings
    token = resolve_client_token(active) or _OFFLINE_PLACEHOLDER_TOKEN
    tls_strategy = cast(_TLSStrategy, active.HATCHET_CLIENT_TLS_STRATEGY)
    host_port = active.HATCHET_CLIENT_HOST_PORT.strip()
    server_url = active.HATCHET_CLIENT_SERVER_URL.strip()

    kwargs: dict[str, Any] = {
        "token": token,
        "tls_config": ClientTLSConfig(strategy=tls_strategy),
    }
    if host_port:
        kwargs["host_port"] = host_port
    if server_url:
        kwargs["server_url"] = server_url
    return ClientConfig(**kwargs)


def get_hatchet() -> Hatchet:
    """取进程级 Hatchet 客户端单例（首次调用按当前 ``settings`` 构造）。"""

    global _hatchet_client
    with _hatchet_lock:
        if _hatchet_client is None:
            _hatchet_client = Hatchet(config=build_client_config())
        return _hatchet_client


def reset_hatchet() -> None:
    """重置进程级 Hatchet 客户端缓存（仅用于测试切换配置后重新构造）。"""

    global _hatchet_client
    with _hatchet_lock:
        _hatchet_client = None


#: 模块级默认 Hatchet 实例，供 ``@hatchet.task(...)`` 声明任务使用（离线导入安全）。
hatchet: Hatchet = get_hatchet()


def collect_workflows(
    task_specs: Sequence[tuple[str, str]] | None = None,
) -> list[BaseWorkflow[Any]]:
    """惰性导入并收集全部后台任务 Workflow/Standalone 实例。"""

    specs = task_specs if task_specs is not None else TASK_SPECS
    workflows: list[BaseWorkflow[Any]] = []
    for module_path, attr_name in specs:
        module = importlib.import_module(module_path)
        workflow = getattr(module, attr_name)
        if not isinstance(workflow, BaseWorkflow):
            raise TypeError(
                f"{module_path}.{attr_name} 必须是 Hatchet Workflow/Standalone，"
                f"实际类型是 {type(workflow).__name__}。"
            )
        workflows.append(workflow)
    return workflows


async def dispose_worker_resources(*, engine: AsyncEngine | None = None) -> None:
    """在 Worker 事件循环关闭前确定性释放异步数据库引擎与进程级 HTTP 客户端。

    每一步失败只记录 warning 而不中断后续清理，避免关停异常掩盖真实退出原因。
    """

    target_engine = engine
    if target_engine is None:
        from app.db.async_session import async_engine

        target_engine = async_engine

    pool = getattr(target_engine, "pool", None)
    if pool is not None:
        try:
            logger.info(
                "hatchet_worker_pool_state",
                worker=WORKER_NAME,
                pool_size=pool.size(),
                checked_out=pool.checkedout(),
            )
        except Exception:  # noqa: BLE001 - 观测失败不阻断关停
            logger.warning("hatchet_worker_pool_state_failed", worker=WORKER_NAME, exc_info=True)

    try:
        await target_engine.dispose()
    except Exception:  # noqa: BLE001 - 关停路径不抛，确保继续关闭 HTTP 客户端
        logger.warning("hatchet_worker_engine_dispose_failed", worker=WORKER_NAME, exc_info=True)

    try:
        await aclose_http_client()
    except Exception:  # noqa: BLE001 - 同上
        logger.warning("hatchet_worker_http_close_failed", worker=WORKER_NAME, exc_info=True)


async def worker_lifespan(*, engine: AsyncEngine | None = None) -> AsyncGenerator[None, None]:
    """Hatchet Worker 生命周期钩子：启动时注册数据库模型解析器并同步运行期热参数，退出时释放资源。"""

    try:
        from app.providers.llm import set_role_resolver
        from app.services import model_config_service, runtime_settings

        set_role_resolver(model_config_service.role_endpoint)
        await asyncio.to_thread(runtime_settings.ensure_runtime_overrides)
    except Exception:  # noqa: BLE001 - 离线/极端环境注册失败记告警而不阻塞 Worker 启动
        logger.warning(
            "hatchet_worker_role_resolver_register_failed", worker=WORKER_NAME, exc_info=True
        )

    try:
        yield
    finally:
        await dispose_worker_resources(engine=engine)


@contextmanager
def _windows_sigquit_compat() -> Iterator[None]:
    """兼容 Windows 缺少 ``signal.SIGQUIT`` 的情况（hatchet-sdk 2.0.1 在 Worker.__init__ 无条件注册）。

    Linux 容器与 CI 环境存在 ``signal.SIGQUIT``，本上下文管理器为纯 no-op。
    """

    if hasattr(signal, "SIGQUIT"):
        yield
        return

    sentinel = object()
    original_signal = signal.signal

    def _safe_signal(sig: Any, handler: Any) -> Any:
        if sig is sentinel:
            return None
        return original_signal(sig, handler)

    setattr(signal, "SIGQUIT", sentinel)
    signal.signal = _safe_signal  # type: ignore[assignment]
    try:
        yield
    finally:
        signal.signal = original_signal
        delattr(signal, "SIGQUIT")


def build_worker(
    *,
    workflows: Sequence[BaseWorkflow[Any]] | None = None,
    name: str = WORKER_NAME,
    slots: int | None = None,
    client: Hatchet | None = None,
    lifespan: Callable[[], AsyncGenerator[Any, Any]] | None = None,
) -> Worker:
    """装配单 Hatchet Worker：先 Fail-Fast 校验 Qwen 词表，再注册任务与生命周期。"""

    tokenizer.verify_ready()
    resolved_workflows = list(workflows) if workflows is not None else collect_workflows()
    resolved_slots = settings.WORKER_SLOTS if slots is None else slots
    resolved_client = client if client is not None else get_hatchet()
    with _windows_sigquit_compat():
        return resolved_client.worker(
            name,
            slots=resolved_slots,
            workflows=resolved_workflows,
            lifespan=lifespan or worker_lifespan,
        )


def run_worker(
    *,
    workflows: Sequence[BaseWorkflow[Any]] | None = None,
    name: str = WORKER_NAME,
    slots: int | None = None,
) -> None:
    """单 Worker 进程主入口（``python -m app.hatchet_app``）。"""

    tokenizer.verify_ready()
    require_live_token()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    worker = build_worker(workflows=workflows, name=name, slots=slots)
    worker.start()


__all__ = [
    "TASK_MODULES",
    "TASK_SPECS",
    "WORKER_NAME",
    "build_client_config",
    "build_worker",
    "collect_workflows",
    "dispose_worker_resources",
    "get_hatchet",
    "has_live_token",
    "hatchet",
    "require_live_token",
    "reset_hatchet",
    "resolve_client_token",
    "run_worker",
    "worker_lifespan",
]


if __name__ == "__main__":
    run_worker()
