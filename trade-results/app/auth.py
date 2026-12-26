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
_sessions: dict[str, tuple[float, bytes]] = {}
_failures: OrderedDict[str, deque[float]] = OrderedDict()
_lock = Lock()
# Rotation tag for in-memory sessions only. Restarting discards sessions and key.
_SESSION_KEY = secrets.token_bytes(32)


def _password_key(password: str) -> bytes:
    return hmac.digest(_SESSION_KEY, password.encode("utf-8"), "sha256")


def login(client: str, candidate: str, password: str) -> tuple[str, int]:
    with _lock:
        now = monotonic()
        failures = _failures.get(client, deque())
        while failures and failures[0] <= now - FAILURE_WINDOW:
            failures.popleft()
        if len(failures) >= MAX_FAILURES:
            return "", 429
        if not hmac.compare_digest(_password_key(candidate), _password_key(password)):
            failures.append(now)
            _failures[client] = failures
            _failures.move_to_end(client)
            if len(_failures) > MAX_TRACKED_CLIENTS:
                _failures.popitem(last=False)
            return "", 403
        _failures.pop(client, None)
        for token, (expiry, _) in list(_sessions.items()):
            if expiry <= now:
                del _sessions[token]
        while len(_sessions) >= MAX_SESSIONS:
            del _sessions[next(iter(_sessions))]
        token = secrets.token_urlsafe(32)
        _sessions[token] = (now + SESSION_AGE, _password_key(password))
        return token, 303


def valid(token: str, password: str) -> bool:
    with _lock:
        session = _sessions.get(token)
        return bool(session and session[0] > monotonic()
                    and hmac.compare_digest(session[1], _password_key(password)))


def logout(token: str) -> None:
    with _lock:
        _sessions.pop(token, None)
