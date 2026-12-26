from __future__ import annotations

import os
from typing import Any

from app.services.runtime_state import RUNTIME_SERVICES, compose_owned_services


DEFAULT_ALLOWED_SERVICES = frozenset({"portal-web", "system-agent", "crawler-worker", "youtube-memo", "book-memo", "caddy", "homeops-executor"})
# Kept for existing callers; all operations read the configured allowlist again
# so an explicit cutover runtime contract cannot restart a K3s-owned Portal.
ALLOWED_SERVICES = DEFAULT_ALLOWED_SERVICES
MAX_LOG_BYTES = 32 * 1024


def allowed_services() -> frozenset[str]:
    configured = os.getenv("HOMEOPS_DOCKER_MANAGED_SERVICES", "").strip()
    requested = (frozenset(item.strip() for item in configured.split(",") if item.strip())
                 if configured else DEFAULT_ALLOWED_SERVICES)
    managed = requested & DEFAULT_ALLOWED_SERVICES
    return managed - (RUNTIME_SERVICES - compose_owned_services())


def collect_diagnostics(
    service: str,
    client: Any | None = None,
    include_runtime_evidence: bool = True,
) -> dict[str, object]:
    _require_allowed_service(service)
    from app.services.ha_docker import call
    result = call(service, 'inspect')
    if result is not None:
        return result
    container = _get_container(service, client)
    logs = _decode_logs(container.logs(tail=100, timestamps=False)) if include_runtime_evidence else []
    return {
        "service": service,
        "container": _container_snapshot(container, include_runtime_evidence=include_runtime_evidence),
        "logs": logs,
    }


def diagnostic_error_code(error: ValueError) -> str:
    if error.args == ("service_container_not_found",):
        return "service_container_not_found"
    if error.args == ("service_not_allowed",):
        return "service_not_allowed"
    return "diagnostic_unavailable"


def collect_all_diagnostics(
    client: Any | None = None,
    managed_services: frozenset[str] | None = None,
) -> list[dict[str, object]]:
    diagnostics: list[dict[str, object]] = []
    managed = allowed_services() if managed_services is None else managed_services
    if not managed <= DEFAULT_ALLOWED_SERVICES:
        raise ValueError("service_not_allowed")
    for service in sorted(managed):
        try:
            diagnostics.append(
                collect_diagnostics(service, client=client, include_runtime_evidence=False)
            )
        except ValueError as exc:
            diagnostics.append(_unavailable_diagnostics(service, diagnostic_error_code(exc)))
        except Exception:
            diagnostics.append(_unavailable_diagnostics(service, "diagnostic_unavailable"))
    return diagnostics


def restart_service(service: str, client: Any | None = None) -> dict[str, object]:
    _require_allowed_service(service)
    from app.services.ha_docker import call
    result = call(service, 'restart')
    if result is not None:
        return result
    container = _get_container(service, client)
    _require_allowed_service(service)
    container.restart(timeout=10)
    container.reload()
    snapshot = _container_snapshot(container)
    return {"service": service, "status": snapshot["status"], "container": snapshot}


def restart_all_services(client: Any | None = None) -> list[dict[str, object]]:
    managed = allowed_services()
    services = sorted(managed - {"portal-web", "caddy", "homeops-executor"}) + [
        service for service in ("portal-web", "caddy", "homeops-executor") if service in managed
    ]
    results: list[dict[str, object]] = []
    for service in services:
        try:
            results.append(restart_service(service, client=client))
        except Exception as exc:
            results.append({"service": service, "status": "failed", "error": str(exc)})
    return results


def _get_container(service: str, client: Any | None) -> Any:
    _require_allowed_service(service)
    containers = (client or _docker_client()).containers.list(
        all=True,
        filters={"label": f"com.docker.compose.service={service}"},
    )
    if len(containers) != 1:
        raise ValueError("service_container_not_found")
    return containers[0]


def _unavailable_diagnostics(service: str, error: str) -> dict[str, object]:
    return {
        "service": service,
        "container": {"status": "unknown", "health": "unknown"},
        "logs": [],
        "error": error,
    }


def _docker_client() -> Any:
    import docker

    return docker.DockerClient(
        base_url=os.getenv("HOMEOPS_DOCKER_HOST", "tcp://docker-socket-proxy:2375")
    )


def _require_allowed_service(service: str) -> None:
    if service not in allowed_services():
        raise ValueError("service_not_allowed")


def _container_snapshot(container: Any, include_runtime_evidence: bool = True) -> dict[str, object]:
    state = container.attrs.get("State", {})
    health = state.get("Health", {})
    stats = (
        container.stats(stream=False)
        if include_runtime_evidence and state.get("Status") == "running"
        else {}
    )
    memory = stats.get("memory_stats", {})
    memory_limit = memory.get("limit") or 0
    memory_percent = round((memory.get("usage", 0) / memory_limit) * 100, 1) if memory_limit else 0.0
    cpu_percent = _cpu_percent(stats)
    return {
        "status": state.get("Status", getattr(container, "status", "unknown")),
        "health": health.get("Status", "none"),
        "exit_code": state.get("ExitCode"),
        "started_at": state.get("StartedAt", ""),
        "cpu_percent": cpu_percent,
        "memory_percent": memory_percent,
    }


def _cpu_percent(stats: dict[str, Any]) -> float:
    cpu_stats = stats.get("cpu_stats", {})
    previous_cpu_stats = stats.get("precpu_stats", {})
    cpu_delta = (cpu_stats.get("cpu_usage", {}).get("total_usage") or 0) - (previous_cpu_stats.get("cpu_usage", {}).get("total_usage") or 0)
    system_delta = (cpu_stats.get("system_cpu_usage") or 0) - (previous_cpu_stats.get("system_cpu_usage") or 0)
    online_cpus = len(cpu_stats.get("cpu_usage", {}).get("percpu_usage") or []) or cpu_stats.get("online_cpus") or 1
    return round((cpu_delta / system_delta) * online_cpus * 100, 1) if cpu_delta > 0 and system_delta > 0 else 0.0


def _decode_logs(raw_logs: bytes) -> list[str]:
    safe_bytes = raw_logs[-MAX_LOG_BYTES:]
    return [line for line in safe_bytes.decode("utf-8", errors="replace").splitlines() if line]
