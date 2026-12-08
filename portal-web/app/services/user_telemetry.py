from collections import Counter, deque
from threading import Lock
from time import monotonic


USER_EVENT_BODY_LIMIT = 4 * 1024
USER_EVENT_RATE = 120
USER_EVENT_WINDOW_SECONDS = 60
_ALLOWED_EVENTS = {
    "global_search_submitted",
    "search_result_opened",
    "security_modal_closed",
    "security_modal_opened",
    "service_opened",
}


class UserTelemetry:
    """Best-effort browser counters separate from authenticated security audit."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._arrivals: deque[float] = deque()
        self._counts: Counter[str] = Counter()

    def allow(self) -> bool:
        # A shared budget keeps the parser bounded regardless of proxy headers.
        with self._lock:
            now = monotonic()
            while self._arrivals and self._arrivals[0] <= now - USER_EVENT_WINDOW_SECONDS:
                self._arrivals.popleft()
            if len(self._arrivals) >= USER_EVENT_RATE:
                return False
            self._arrivals.append(now)
            return True

    def record(self, event: object) -> None:
        if isinstance(event, str) and event in _ALLOWED_EVENTS:
            with self._lock:
                self._counts[event] += 1

    def render(self) -> str:
        with self._lock:
            counts = sorted(self._counts.items())
        lines = [
            "# HELP portal_user_events_total Client-reported user activity by event type.",
            "# TYPE portal_user_events_total counter",
        ]
        lines.extend(f'portal_user_events_total{{event="{event}"}} {count}' for event, count in counts)
        return "\n".join(lines) + "\n"


USER_TELEMETRY = UserTelemetry()
