"""T4 结构与注册守卫（#297）：零 Celery/worker_loop/worker-build 残留与单 Hatchet Worker 契约。

本文件通过公开入口与仓库静态结构守卫四条不可回归的不变量：
1. 单 Worker 注册清单包含全部 4 类任务（``index-document``、``run-eval``、``run-side-evidence``、
   ``index-sweeper``）；
2. 已退役的 ``app/celery_app.py``、``app/db/worker_loop.py`` 及相关历史单测文件已彻底删除；
3. ``app/``、``pyproject.toml``、``deploy/docker-compose.yml``、``deploy/Dockerfile`` 与
   ``scripts/`` 中不再出现 ``celery`` / ``kombu`` / ``worker_loop`` / ``worker-build`` 残留；
4. ``deploy/docker-compose.yml`` 落地 ``hatchet-lite`` + ``hatchet-setup`` + 唯一 ``worker``，
   且 ``deploy/init/`` 包含 ``hatchet`` 独立建库脚本。
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]

_FORBIDDEN_PATTERN = re.compile(
    r"(celery|kombu|worker_loop|worker-build|worker_build)",
    flags=re.IGNORECASE,
)

# 仅豁免冻结评测语料（eval/corpus/config_reference.md）历史重标脚本中的章节标题字面量。
_FROZEN_CORPUS_SCRIPT_ALLOWLIST: frozenset[str] = frozenset({"scripts/relabel_h3.py"})


def _scan_targets() -> list[Path]:
    targets: list[Path] = [
        REPO_ROOT / "pyproject.toml",
        REPO_ROOT / "deploy" / "docker-compose.yml",
        REPO_ROOT / "deploy" / "Dockerfile",
    ]
    targets.extend(sorted((REPO_ROOT / "app").rglob("*.py")))
    for path in sorted((REPO_ROOT / "scripts").rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in _FROZEN_CORPUS_SCRIPT_ALLOWLIST:
            continue
        targets.append(path)
    return targets


def test_single_worker_registers_all_four_hatchet_tasks() -> None:
    """单 Worker 必须注册全部 4 类后台任务，不多不少。"""

    from app.hatchet_app import collect_workflows

    workflows = collect_workflows()
    names = [wf.name for wf in workflows]

    assert len(workflows) == 4
    assert set(names) == {
        "index-document",
        "run-eval",
        "run-side-evidence",
        "index-sweeper",
    }


def test_legacy_celery_and_worker_loop_files_are_deleted() -> None:
    """旧 Celery 应用、常驻事件循环桥接层及其专属测试必须已彻底删除。"""

    removed = (
        "app/celery_app.py",
        "app/db/worker_loop.py",
        "tests/test_worker_loop.py",
        "tests/test_integration_worker_loop.py",
    )
    still_present = [rel for rel in removed if (REPO_ROOT / rel).exists()]
    assert still_present == [], f"以下已退役文件仍残留在仓库中: {still_present}"


def test_zero_celery_or_worker_loop_leftovers_in_code_and_deploy() -> None:
    """运行期源码、依赖清单、容器编排与运维脚本中零 Celery/Kombu/worker_loop/worker-build 残留。"""

    hits: list[str] = []
    for path in _scan_targets():
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            if _FORBIDDEN_PATTERN.search(line):
                hits.append(f"{rel}:{lineno}: {line.strip()}")

    assert hits == [], "发现未清理的旧任务框架残留:\n" + "\n".join(hits)


def test_docker_compose_defines_hatchet_lite_setup_and_single_worker() -> None:
    """Docker Compose 必须落地 hatchet-lite + hatchet-setup + 单 worker（无 worker-build）。"""

    compose_path = REPO_ROOT / "deploy" / "docker-compose.yml"
    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = data["services"]

    assert "hatchet-lite" in services
    assert "hatchet-setup" in services
    assert "worker" in services
    assert "worker-build" not in services

    hatchet_lite = services["hatchet-lite"]
    assert hatchet_lite["image"] == "ghcr.io/hatchet-dev/hatchet/hatchet-lite:latest"
    assert hatchet_lite["container_name"] == "rag-hatchet"
    assert "hatchet" in hatchet_lite["environment"]["DATABASE_URL"]
    assert "healthcheck" in hatchet_lite

    hatchet_setup = services["hatchet-setup"]
    assert hatchet_setup["restart"] == "no"
    assert "hatchet" in hatchet_setup["environment"]["DATABASE_URL"]
    setup_cmd = "\n".join(hatchet_setup["command"])
    assert "test -n" in setup_cmd
    assert hatchet_setup["depends_on"]["hatchet-lite"]["condition"] == "service_healthy"

    worker = services["worker"]
    assert worker["command"] == ["python", "-m", "app.hatchet_app"]
    assert worker["environment"]["HATCHET_CLIENT_HOST_PORT"] == "hatchet-lite:7077"
    assert worker["environment"]["HATCHET_CLIENT_SERVER_URL"] == "http://hatchet-lite:8888"
    assert worker["environment"]["HATCHET_CLIENT_TLS_STRATEGY"] == "none"
    assert worker["environment"]["HATCHET_CLIENT_TOKEN_FILE"] == "/hatchet-token/token"
    assert worker["depends_on"]["hatchet-setup"]["condition"] == "service_completed_successfully"
    assert any("hatchet_token:/hatchet-token" in vol for vol in worker["volumes"])

    api = services["api"]
    assert api["environment"]["HATCHET_CLIENT_HOST_PORT"] == "hatchet-lite:7077"
    assert api["environment"]["HATCHET_CLIENT_SERVER_URL"] == "http://hatchet-lite:8888"
    assert api["environment"]["HATCHET_CLIENT_TLS_STRATEGY"] == "none"
    assert api["environment"]["HATCHET_CLIENT_TOKEN_FILE"] == "/hatchet-token/token"
    assert api["depends_on"]["hatchet-setup"]["condition"] == "service_completed_successfully"
    assert any("hatchet_token:/hatchet-token" in vol for vol in api["volumes"])


def test_postgres_init_creates_hatchet_database() -> None:
    """PostgreSQL 初始化目录必须包含创建独立 hatchet 数据库的脚本。"""

    init_dir = REPO_ROOT / "deploy" / "init"
    sql_texts = [p.read_text(encoding="utf-8") for p in sorted(init_dir.glob("*.sql"))]
    combined = "\n".join(sql_texts)
    assert re.search(r"CREATE\s+DATABASE\s+hatchet\b", combined, flags=re.IGNORECASE), (
        "deploy/init/*.sql 缺少 CREATE DATABASE hatchet"
    )
