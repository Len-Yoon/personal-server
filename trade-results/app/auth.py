"""Browser sessions and password attempt limits for the trade dashboard."""
import hmac
import secrets
from collections import OrderedDict, deque
from threading import Lock
from time import monotonic

COOKIE = "__Host-trade-results"
SESSION_AGE = 8 * 60 * 60
FAILURE_WINDOW = 60
MAX_FAILURES = 12
MAX_SESSIONS = 1024
MAX_TRACKED_CLIENTS = 1024
_sessions: dict[str, float] = {}
_failures: OrderedDict[str, deque[float]] = OrderedDict()
_lock = Lock()
# Keep only the active server configuration, never a submitted password.
# All accesses are under _lock. Rotation invalidates even unexpired tokens.
_configured: bytes | None = None


def _sync_configuration(password: str) -> bytes:
    global _configured
    current = password.encode("utf-8")
    if _configured is None or not hmac.compare_digest(current, _configured):
        _sessions.clear()
        _configured = current
    return current


def login(client: str, candidate: str, password: str) -> tuple[str, int]:
    with _lock:
        configured = _sync_configuration(password)
        now = monotonic()
        failures = _failures.get(client, deque())
        while failures and failures[0] <= now - FAILURE_WINDOW:
            failures.popleft()
        if len(failures) >= MAX_FAILURES:
            return "", 429
        if not hmac.compare_digest(candidate.encode("utf-8"), configured):
            failures.append(now)
            _failures[client] = failures
            _failures.move_to_end(client)
            if len(_failures) > MAX_TRACKED_CLIENTS:
                _failures.popitem(last=False)
            return "", 403
        _failures.pop(client, None)
        for token, expiry in list(_sessions.items()):
            if expiry <= now:
                del _sessions[token]
        while len(_sessions) >= MAX_SESSIONS:
            del _sessions[next(iter(_sessions))]
        token = secrets.token_urlsafe(32)
        _sessions[token] = now + SESSION_AGE
        return token, 303


def valid(token: str, password: str) -> bool:
    with _lock:
        _sync_configuration(password)
        expiry = _sessions.get(token)
        return expiry is not None and expiry > monotonic()


def logout(token: str) -> None:
    with _lock:
        _sessions.pop(token, None)
