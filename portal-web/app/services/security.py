import json
import os
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock, RLock
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

import fcntl

from app.services.admin_status import format_status_checked_at
from app.services.session_store import SQLiteSessionStore, PostgresSessionStore
from app.services.ha_backend import runtime


PROJECT_DATA_ROOT = next(
    (
        parent / "data"
        for parent in Path(__file__).resolve().parents
        if (parent / "docker-compose.yml").exists()
    ),
    Path("/app/data"),
)
LOG_PATH = Path(os.getenv("SECURITY_LOG_PATH", PROJECT_DATA_ROOT / "logs" / "security-events.txt"))
LOG_TIMEZONE = ZoneInfo(os.getenv("SECURITY_LOG_TIMEZONE", "Asia/Seoul"))
AUTH_RATE_LIMIT_MAX_FAILURES = int(os.getenv("AUTH_RATE_LIMIT_MAX_FAILURES", "5"))
AUTH_RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("AUTH_RATE_LIMIT_WINDOW_SECONDS", "300"))
AUTH_RATE_LIMIT_STATE_PATH = Path(
    os.getenv("AUTH_RATE_LIMIT_STATE_PATH", "").strip()
    or LOG_PATH.parent / "auth-rate-limit-state.json"
)
AUTH_SESSION_MAX_ENTRIES = max(1, int(os.getenv("AUTH_SESSION_MAX_ENTRIES", "1024")))

AUTH_SESSION_STORE = (
    SQLiteSessionStore(Path(os.environ["AUTH_SESSION_STATE_PATH"].strip()), AUTH_SESSION_MAX_ENTRIES)
    if os.getenv("AUTH_SESSION_STATE_PATH", "").strip() else None
)
if runtime() is not None:
    AUTH_SESSION_STORE = PostgresSessionStore(AUTH_SESSION_MAX_ENTRIES)
_HA_AUTH_STATE = None

_AUTH_FAILURES: dict[tuple[str, str], list[datetime]] = {}
_AUTH_SESSIONS: dict[str, tuple[str, datetime]] = {}
_AUTH_SESSIONS_LOCK = RLock()
_AUDIT_TAIL_BYTES = 512 * 1024
_PUBLIC_AUTH_FAILURES = {
    "file_access_password_failed",
    "file_access_password_missing",
    "file_access_rate_limited",
    "portfolio_admin_login_failed",
    "portfolio_admin_password_missing",
    "portfolio_admin_rate_limited",
    "portfolio_admin_save_blocked",
    "security_dashboard_auth_failed",
    "security_dashboard_blocked",
    "security_dashboard_rate_limited",
}
_PUBLIC_AUTH_AUDIT_LOCK = Lock()
_PUBLIC_AUTH_AUDIT_NEXT: dict[str, float] = {}


SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https://img.youtube.com https://image.aladin.co.kr "
        "https://books.google.com https://covers.openlibrary.org; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-src 'self' https://www.youtube.com"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def append_security_event(event: str, **details: Any) -> None:
    if event in _PUBLIC_AUTH_FAILURES:
        # Sample each category independently. Client-controlled IDs must not
        # expand the number or size of authentication audit samples.
        with _PUBLIC_AUTH_AUDIT_LOCK:
            tick = monotonic()
            if tick < _PUBLIC_AUTH_AUDIT_NEXT.get(event, float("-inf")):
                return
            _PUBLIC_AUTH_AUDIT_NEXT[event] = tick + 60
        if isinstance(client := details.get("client"), str):
            details["client"] = client[:256]
    now = datetime.now(LOG_TIMEZONE)
    if (backend := runtime()) is not None:
        with backend.state_transaction("portal-web", "security_events", {"events": []}) as state:
            state["events"].append({"timestamp": now.isoformat(), "event": event, "details": details})
            state["events"] = state["events"][-500:]
        return
    log_path = _daily_log_path(now)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "timestamp": now.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "event": event,
        "details": details,
    }
    with log_path.open("a", encoding="utf-8") as log_file:
        log_file.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")


def auth_rate_limited(scope: str, identifier: str) -> bool:
    with _auth_rate_limit_lock():
        _reload_auth_failures()
        if _prune_expired_auth_failures():
            _persist_auth_failures()
        return len(_AUTH_FAILURES.get((scope, identifier), [])) >= AUTH_RATE_LIMIT_MAX_FAILURES


def record_auth_failure(scope: str, identifier: str) -> bool:
    """Record one failed attempt and return whether it was already rate-limited."""
    with _auth_rate_limit_lock():
        _reload_auth_failures()
        _prune_expired_auth_failures()
        key = (scope, identifier)
        failures = _AUTH_FAILURES.get(key, [])
        if len(failures) >= AUTH_RATE_LIMIT_MAX_FAILURES:
            return True
        failures.append(datetime.now(LOG_TIMEZONE))
        _AUTH_FAILURES[key] = failures
        _persist_auth_failures()
        return False


def clear_auth_failures(scope: str, identifier: str) -> None:
    with _auth_rate_limit_lock():
        _reload_auth_failures()
        changed = _prune_expired_auth_failures()
        if _AUTH_FAILURES.pop((scope, identifier), None) is not None:
            changed = True
        if changed:
            _persist_auth_failures()


def create_auth_session(scope: str, max_age_seconds: int) -> str:
    if AUTH_SESSION_STORE is not None:
        return AUTH_SESSION_STORE.create(scope, max_age_seconds)
    with _AUTH_SESSIONS_LOCK:
        _prune_expired_auth_sessions()
        while len(_AUTH_SESSIONS) >= AUTH_SESSION_MAX_ENTRIES:
            oldest_token = min(_AUTH_SESSIONS, key=lambda token: _AUTH_SESSIONS[token][1])
            _AUTH_SESSIONS.pop(oldest_token)

        token = secrets.token_urlsafe(32)
        while token in _AUTH_SESSIONS:
            token = secrets.token_urlsafe(32)
        _AUTH_SESSIONS[token] = (
            scope,
            datetime.now(LOG_TIMEZONE) + timedelta(seconds=max_age_seconds),
        )
    return token


def has_auth_session(scope: str, token: str) -> bool:
    if AUTH_SESSION_STORE is not None:
        return AUTH_SESSION_STORE.validate(scope, token)
    with _AUTH_SESSIONS_LOCK:
        _prune_expired_auth_sessions()
        session = _AUTH_SESSIONS.get(token)
        return bool(session and session[0] == scope)


def is_production_environment() -> bool:
    return os.getenv("APP_ENV", "").strip().lower() == "production"


def admin_password() -> str:
    return (os.getenv("ADMIN_STATUS_PASSWORD", "").strip()
            or os.getenv("FILE_MANAGER_PASSWORD", "").strip()
            or os.getenv("DELETE_PASSWORD", "").strip())


def password_matches(provided: str, configured: str) -> bool:
    try:
        return secrets.compare_digest(provided.encode("utf-8"), configured.encode("utf-8"))
    except (AttributeError, UnicodeError):
        return False


def requires_secure_cookie(request: Any) -> bool:
    """Keep public HTTPS sessions secure even behind an HTTP reverse proxy."""
    hostname = (request.url.hostname or "").lower()
    return (
        is_production_environment()
        or request.url.scheme == "https"
        or hostname == "len.pe.kr"
        or hostname.endswith(".len.pe.kr")
    )


def read_recent_events(limit: int = 8) -> list[dict[str, Any]]:
    if (backend := runtime()) is not None:
        return list(reversed(backend.read_state("portal-web", "security_events", {"events": []})["events"][-limit:]))
    events = []
    for log_path in _list_daily_logs(limit=7):
        try:
            with log_path.open("rb") as log:
                size = log.seek(0, os.SEEK_END)
                start = max(0, size - _AUDIT_TAIL_BYTES)
                log.seek(max(0, start - 1))
                tail = log.read(_AUDIT_TAIL_BYTES + 1)
        except OSError:
            continue
        if start:
            _, _, tail = tail.partition(b"\n")
        lines = tail.splitlines()
        for line in reversed(lines[-200:]):
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(event, dict):
                event = {
                    **event,
                    "timestamp": format_status_checked_at(str(event.get("timestamp") or "")),
                }
            events.append(event)
            if len(events) >= limit:
                return events
    return events


def security_status() -> dict[str, Any]:
    today_log_path = _daily_log_path(datetime.now(LOG_TIMEZONE))
    return {
        "log_path": str(today_log_path),
        "log_files": [str(path) for path in _list_daily_logs(limit=7)],
        "recent_events": read_recent_events(),
        "headers": list(SECURITY_HEADERS.keys()),
        "file_policy": {
            "max_upload_mb": int(os.getenv("FILE_MAX_UPLOAD_MB", "25")),
            "blocked_extensions": sorted(_blocked_extensions()),
            "allowed_extensions": sorted(_allowed_extensions()),
        },
    }


def _allowed_extensions() -> set[str]:
    raw = os.getenv("FILE_ALLOWED_EXTENSIONS", "").strip()
    if not raw:
        return set()
    return {extension.strip().lower().lstrip(".") for extension in raw.split(",") if extension.strip()}


def _blocked_extensions() -> set[str]:
    raw = os.getenv(
        "FILE_BLOCKED_EXTENSIONS",
        "app,bat,cmd,com,dll,dmg,exe,jar,js,msi,php,ps1,sh,vbs",
    )
    return {extension.strip().lower().lstrip(".") for extension in raw.split(",") if extension.strip()}


@contextmanager
def _auth_rate_limit_lock():
    global _HA_AUTH_STATE
    if (backend := runtime()) is not None:
        # The PG transaction holds the complete load/check/modify/save boundary.
        with _AUTH_SESSIONS_LOCK, backend.state_transaction("portal-web", "auth_failures", {}) as state:
            _HA_AUTH_STATE = state
            try:
                yield
            finally:
                _HA_AUTH_STATE = None
        return
    lock_path = AUTH_RATE_LIMIT_STATE_PATH.with_name(f".{AUTH_RATE_LIMIT_STATE_PATH.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _reload_auth_failures() -> None:
    _AUTH_FAILURES.clear()
    _AUTH_FAILURES.update(_read_auth_failures())


def _read_auth_failures() -> dict[tuple[str, str], list[datetime]]:
    try:
        if runtime() is not None:
            raw_state = _HA_AUTH_STATE if _HA_AUTH_STATE is not None else runtime().read_state("portal-web", "auth_failures", {})
        else:
            raw_state = json.loads(AUTH_RATE_LIMIT_STATE_PATH.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return {}

    if not isinstance(raw_state, dict):
        return {}

    failures: dict[tuple[str, str], list[datetime]] = {}
    for scope, identifiers in raw_state.items():
        if not isinstance(scope, str) or not isinstance(identifiers, dict):
            continue
        for identifier, timestamps in identifiers.items():
            if not isinstance(identifier, str) or not isinstance(timestamps, list):
                continue
            parsed_timestamps = [_parse_auth_failure_timestamp(timestamp) for timestamp in timestamps]
            valid_timestamps = [timestamp for timestamp in parsed_timestamps if timestamp is not None]
            if valid_timestamps:
                failures[(scope, identifier)] = valid_timestamps
    return failures


def _parse_auth_failure_timestamp(timestamp: object) -> datetime | None:
    if not isinstance(timestamp, str):
        return None
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=LOG_TIMEZONE)
    return parsed.astimezone(LOG_TIMEZONE)


def _prune_expired_auth_failures() -> bool:
    cutoff = datetime.now(LOG_TIMEZONE) - timedelta(seconds=AUTH_RATE_LIMIT_WINDOW_SECONDS)
    pruned = {
        key: [failed_at for failed_at in failures if failed_at >= cutoff]
        for key, failures in _AUTH_FAILURES.items()
    }
    active = {key: failures for key, failures in pruned.items() if failures}
    if active != _AUTH_FAILURES:
        _AUTH_FAILURES.clear()
        _AUTH_FAILURES.update(active)
        return True
    return False


def _persist_auth_failures() -> None:
    state: dict[str, dict[str, list[str]]] = {}
    for (scope, identifier), failures in _AUTH_FAILURES.items():
        state.setdefault(scope, {})[identifier] = [failed_at.isoformat() for failed_at in failures]

    if runtime() is not None:
        if _HA_AUTH_STATE is None:
            raise runtime().DatabaseUnavailable("auth_state_transaction_required")
        _HA_AUTH_STATE.clear()
        _HA_AUTH_STATE.update(state)
        return

    temporary_path = AUTH_RATE_LIMIT_STATE_PATH.with_name(
        f".{AUTH_RATE_LIMIT_STATE_PATH.name}.{secrets.token_hex(8)}.tmp"
    )
    try:
        AUTH_RATE_LIMIT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with temporary_path.open("w", encoding="utf-8") as state_file:
            json.dump(state, state_file, ensure_ascii=False, separators=(",", ":"))
            state_file.flush()
            os.fsync(state_file.fileno())
        os.replace(temporary_path, AUTH_RATE_LIMIT_STATE_PATH)
    finally:
        temporary_path.unlink(missing_ok=True)


def _prune_expired_auth_sessions() -> None:
    now = datetime.now(LOG_TIMEZONE)
    expired_tokens = [
        token
        for token, (_, expires_at) in _AUTH_SESSIONS.items()
        if expires_at < now
    ]
    for token in expired_tokens:
        _AUTH_SESSIONS.pop(token, None)


def _daily_log_path(target: datetime) -> Path:
    suffix = target.strftime("%Y-%m-%d")
    if LOG_PATH.suffix:
        return LOG_PATH.with_name(f"{LOG_PATH.stem}-{suffix}{LOG_PATH.suffix}")
    return LOG_PATH / f"security-events-{suffix}.txt"


def _list_daily_logs(limit: int | None = None) -> list[Path]:
    directory = LOG_PATH.parent if LOG_PATH.suffix else LOG_PATH
    if not directory.exists():
        return []

    if LOG_PATH.suffix:
        pattern = f"{LOG_PATH.stem}-*{LOG_PATH.suffix}"
    else:
        pattern = "security-events-*.txt"

    logs = sorted(directory.glob(pattern), reverse=True)
    return logs[:limit] if limit else logs
