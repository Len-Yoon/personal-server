"""Steady local checks of public endpoints, independent of GitHub timing."""
from datetime import datetime, timezone
from http.client import HTTPSConnection, HTTPException
import json
import logging
import re
import threading
import time

LOG = logging.getLogger(__name__)
RUN_PATH = ("/repos/Len-Yoon/personal-server/actions/workflows/public-uptime-monitor.yml"
            "/runs?branch=main&event=schedule&per_page=3")
KEY = "public_watch_v1"
SERVICES = {
    "len.pe.kr": "portal-web", "news.len.pe.kr": "crawler-worker",
    "memo.len.pe.kr": "youtube-memo", "books.len.pe.kr": "book-memo",
    "trades.len.pe.kr": "trade-results",
}
ERRORS = (OSError, HTTPException, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError)


class OriginBusy(Exception):
    """A previous request is still running, so no new sample was taken."""


_SLOTS = {host: threading.BoundedSemaphore(1) for host in (*SERVICES, "api.github.com")}
_DEADLINE = 8


def fetch(host, path, limit=16384):
    # DNS and slow trickle reads can exceed a socket timeout. Never queue behind
    # a stuck request or let a single origin consume another origin's slot.
    slot = _SLOTS[host]
    if not slot.acquire(blocking=False):
        raise OriginBusy
    result = []

    def worker():
        try:
            result.append(_fetch(host, path, limit))
        except ERRORS:
            pass
        finally:
            slot.release()

    thread = threading.Thread(target=worker, daemon=True)
    try:
        thread.start()
    except RuntimeError:
        slot.release()
        raise
    thread.join(_DEADLINE)
    if thread.is_alive() or not result:
        raise TimeoutError("public request unavailable")
    return result[0]


def _fetch(host, path, limit):
    # No redirect following, credentials, environment proxies or response logging.
    connection = HTTPSConnection(host, timeout=5)
    try:
        connection.request("GET", path, headers={"User-Agent": "public-watch", "Cache-Control": "no-cache"})
        response = connection.getresponse()
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("response size")
        return response.status, data.decode("utf-8"), response.getheader("Location")
    finally:
        connection.close()


def schedule_age(now):
    try:
        code, body, _ = fetch("api.github.com", RUN_PATH, 262144)
        if code != 200:
            return None
        runs = json.loads(body)["workflow_runs"]
        for run in runs:
            if run["event"] != "schedule" or run["head_branch"] != "main":
                continue
            if run["status"] != "completed" or run["conclusion"] != "success":
                continue
            stamp = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
            age = (now - stamp).total_seconds()
            return age if age >= 0 else None
    except (AttributeError, OriginBusy, *ERRORS):
        return None
    return None


def probe(host, service):
    def valid(path, status):
        code, body, _ = fetch(host, path)
        obj = json.loads(body)
        return code == 200 and isinstance(obj, dict) and obj.get("service") == service and obj.get("status") == status

    try:
        if not valid("/health", "ok"):
            return False
        if service == "portal-web":
            path = "/admin/status"
        elif service == "trade-results":
            code, _, redirect = fetch(host, "/")
            path = "/auth/login"
            if code != 303 or redirect not in (path, "https://" + host + path):
                return False
        else:
            return valid("/ready", "ready")
        code, body, _ = fetch(host, path)
        return bool(code == 200 and re.search(r'<form[^>]*\saction="' + path + r'"[\s>]', body)
                    and re.search(r'<input[^>]*\stype="password"[\s>]', body))
    except OriginBusy:
        return None
    except ERRORS:
        return False


def check_once(client, namespace, name, send, now):
    age = schedule_age(now)
    data = client.get_config_map(namespace, name).get("data") or {}
    old = json.loads(data.get(KEY, "{}"))
    if not isinstance(old, dict):
        raise ValueError("invalid watch state")
    gap = age is None or age > 1200
    # A successful GitHub run must not pause local checks or clear an incident.
    previous = old.get("open", [])
    active = [s for s in SERVICES.values() if s in previous]
    retry = old.get("failed", [])
    results = {s: probe(h, s) for h, s in SERVICES.items()}
    failed = [s for s, ok in results.items() if ok is not True]
    busy = [s for s, ok in results.items() if ok is None]
    opened = [s for s in failed if s in retry and s not in active]
    closed = [s for s in active if s not in failed and s not in retry]
    unknown = min(3, int(old.get("unknown", 0)) + 1) if age is None else 0
    # A routine scheduling delay only changes the recorded state. Escalate prolonged gaps.
    alarm = (age is not None and age >= 43200) or unknown >= 3
    alerted = bool(old.get("alerted"))
    lines = []
    if alarm and not alerted:
        lines.append("GitHub 예약 점검 성공을 12시간 동안 확인하지 못했거나 조회가 3회 실패했습니다. N100 자체 점검은 계속됩니다.")
        alerted = True
    elif alerted and not gap:
        lines.append("GitHub 예약 점검이 정상화됐습니다.")
        alerted = False
    unavailable = [s for s in opened if s in busy or s in old.get("busy", [])]
    rejected = [s for s in opened if s not in unavailable]
    if unavailable:
        lines.append("이전 요청 지연으로 공개 점검 불가 · " + ", ".join(unavailable))
    if rejected:
        lines.append("N100에서 두 차례 공개 점검 실패 · " + ", ".join(rejected))
    if closed:
        lines.append("N100에서 두 차례 정상 확인 · " + ", ".join(closed))
    if lines and not send("[공개 감시 경로]\n" + "\n".join(lines)):
        raise RuntimeError("notification rejected")
    state = {"gap": gap, "unknown": unknown, "alerted": alerted, "failed": failed, "busy": busy,
             "open": [s for s in active if s not in closed] + opened}
    if state != old:
        client.patch_config_map(namespace, name, {KEY: json.dumps(state, separators=(",", ":"))})
    LOG.info("public_watch github_gap=%s failed_count=%d", gap, len(failed))


def run(client, namespace, name, send):
    while True:
        started = time.monotonic()
        try:
            check_once(client, namespace, name, send, datetime.now(timezone.utc))
        except Exception as exc:
            LOG.warning("public_watch_failed error_type=%s", type(exc).__name__)
        time.sleep(max(1, 300 - (time.monotonic() - started)))
