import os
import re
from http.client import HTTPException
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen, Request
from app.services.ha_backend import runtime
from app.services import ha_reads
import json


DEFAULT_AGENT_URL = "http://system-agent:8010"
RECOVERY_EVENT_FIELDS = ("timestamp", "component", "event", "status", "action")
RECOVERY_EVENT_LIMIT = 10
HEALTH_RESPONSE_MAX_BYTES = 16 * 1024
_AGENT_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")


def _agent_request(agent_url, path):
    if (backend := runtime()) is None:
        url = f"{agent_url.rstrip('/')}{path}"
        token = os.getenv("SYSTEM_AGENT_PORTAL_TOKEN", "")
        if path in {"/metrics", "/recovery-events"} and _AGENT_TOKEN.fullmatch(token):
            request = Request(url)
            request.add_unredirected_header("Authorization", f"Bearer {token}")
            return request
        return url
    target = os.getenv("HA_SYSTEM_TARGET_NODE")
    endpoint = os.getenv("HA_SYSTEM_AGENT_URL_" + (target or ""), "").rstrip("/")
    if target not in {"A", "B"} or not endpoint:
        raise backend.DatabaseUnavailable("explicit_system_target_required")
    return Request(endpoint + path, headers={"X-HA-Target-Node": target})


def _service_health_targets() -> list[dict[str, str]]:
    """Return Compose defaults or the K3s bridge endpoints supplied at runtime."""
    return [
        {"name": "뉴스 허브", "url": os.getenv("NEWS_HEALTH_URL", "http://crawler-worker:8001/health")},
        {"name": "유튜브 메모", "url": os.getenv("YOUTUBE_HEALTH_URL", "http://youtube-memo:8002/health")},
        {"name": "책 메모", "url": os.getenv("BOOKS_HEALTH_URL", "http://book-memo:8003/health")},
        {"name": "시스템 상태", "url": os.getenv("SYSTEM_AGENT_HEALTH_URL", "http://system-agent:8010/health")},
    ]


def get_dashboard_status(agent_url: str | None = None, timeout: float = 1.5) -> dict[str, Any]:
    if _truthy(os.getenv("DEMO_MODE", "")):
        return _demo_status()

    agent_url = agent_url or os.getenv("SYSTEM_AGENT_URL", DEFAULT_AGENT_URL)

    try:
        if ha_reads.enabled():
            value=ha_reads.read("system","/metrics")
            if type(value) is not dict:raise OSError("internal_read_unavailable")
            return value
        with urlopen(_agent_request(agent_url, "/metrics"), timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (OSError, URLError, json.JSONDecodeError):
        return _unavailable_status()


def _demo_status() -> dict[str, Any]:
    return {
        "demo_mode": True,
        "overall_status": "ok",
        "host": {
            "source": "demo",
            "cpu_percent": 18.0,
            "memory_percent": 43.0,
            "disk_percent": 61.0,
            "uptime_seconds": 274200,
        },
        "disk": {"percent": 61.0, "level": "ok"},
        "files": {"file_count": 12, "total_bytes": 734003200},
        "backup": {"exists": True, "latest_name": "20260701-030000"},
        "containers": [
            {"name": "portal-web", "status": "running"},
            {"name": "youtube-memo", "status": "running"},
            {"name": "book-memo", "status": "running"},
            {"name": "system-agent", "status": "running"},
        ],
        "status_checks": [
            {"key": "host", "label": "호스트 수집", "status": "ok", "detail": "정상"},
            {"key": "backup", "label": "백업", "status": "ok", "detail": "정상"},
            {"key": "disk", "label": "디스크", "status": "ok", "detail": "정상"},
            {"key": "files", "label": "파일함", "status": "ok", "detail": "정상"},
        ],
        "warnings": [],
    }


def get_service_health(timeout: float = 1.0) -> list[dict[str, Any]]:
    if _truthy(os.getenv("DEMO_MODE", "")):
        return [
            {
                "name": target["name"],
                "status": "ok",
                "url": target["url"],
                "demo_mode": True,
            }
            for target in _service_health_targets()
        ]

    return [_check_service(target, timeout) for target in _service_health_targets()]


def get_recovery_events(agent_url: str | None = None, timeout: float = 1.0) -> list[dict[str, str]]:
    """Fetch only the system-agent's sanitized recovery event contract."""
    if _truthy(os.getenv("DEMO_MODE", "")):
        return []

    agent_url = agent_url or os.getenv("SYSTEM_AGENT_URL", DEFAULT_AGENT_URL)
    try:
        if ha_reads.enabled():
            payload=ha_reads.read("system","/recovery-events")
        else:
            with urlopen(_agent_request(agent_url, "/recovery-events"), timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
    except (OSError, URLError, UnicodeError, HTTPException, json.JSONDecodeError):
        return []

    if not isinstance(payload, list):
        return []

    events: list[dict[str, str]] = []
    for entry in payload[:RECOVERY_EVENT_LIMIT]:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(field), str) for field in RECOVERY_EVENT_FIELDS
        ):
            return []
        events.append({field: entry[field] for field in RECOVERY_EVENT_FIELDS})
    return events


def _check_service(target: dict[str, str], timeout: float) -> dict[str, Any]:
    try:
        if ha_reads.enabled():
            names={"뉴스 허브":"news","유튜브 메모":"youtube","책 메모":"books","시스템 상태":"system"}
            payload=ha_reads.read(names[target["name"]],"/health")
            raw=json.dumps(payload,allow_nan=False).encode();remaining=None
        else:
            with urlopen(target["url"], timeout=timeout) as response:
                raw = response.read(HEALTH_RESPONSE_MAX_BYTES + 1)
                remaining = getattr(response, "length", None)
        # Bounded HTTPResponse.read() does not raise for a short Content-Length body.
        if isinstance(remaining, int) and remaining > 0:
            raise ValueError("incomplete health response")
        if len(raw) > HEALTH_RESPONSE_MAX_BYTES:
            raise ValueError("health response exceeds limit")
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("health response must be an object")
        status = payload.get("status", "unknown")
        if not isinstance(status, str) or not status.strip() or len(status) > 64:
            raise ValueError("invalid health status")
    except (OSError, URLError, UnicodeError, HTTPException, ValueError, RecursionError):
        return {
            "name": target["name"],
            "status": "unavailable",
            "url": target["url"],
        }
    return {
        "name": target["name"],
        "status": status,
        "url": target["url"],
    }


def _unavailable_status() -> dict[str, Any]:
    return {
        "demo_mode": False,
        "overall_status": "unavailable",
        "host": {
            "source": "unavailable",
            "cpu_percent": None,
            "memory_percent": None,
            "disk_percent": None,
            "uptime_seconds": None,
        },
        "disk": {"percent": None, "level": "unknown"},
        "files": {"file_count": 0, "total_bytes": 0},
        "backup": {"exists": False, "latest_name": ""},
        "containers": [],
        "status_checks": [
            {"key": "system-agent", "label": "시스템 에이전트", "status": "unavailable", "detail": "연결 실패"},
        ],
        "warnings": ["system_agent_unavailable"],
    }


def _truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def get_service_backups(timeout: float = 1.5) -> dict[str, Any]:
    """Read an internal, secret-free Relay view; never query Kubernetes here."""
    if not os.getenv("BACKUP_STATUS_URL") and not os.getenv("KUBERNETES_SERVICE_HOST"):
        return {}  # Standalone development has no Kubernetes Relay.
    url = os.getenv("BACKUP_STATUS_URL", "http://sre-telegram-relay.monitoring.svc.cluster.local:8080/backup-status")
    try:
        with urlopen(url, timeout=timeout) as response:
            raw = response.read(32769)
            if len(raw) > 32768:
                return {}
            values = json.loads(raw)
            return values if isinstance(values, dict) else {}
    except (OSError, URLError, ValueError):
        return {}
