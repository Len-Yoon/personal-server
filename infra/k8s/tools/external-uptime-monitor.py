#!/usr/bin/env python3
"""Probe the public services from a host outside N100 and report checker liveness.

Run with --heartbeat-url-file pointing to a private file containing the HTTPS
ping URL of an independent dead-man monitor. Configure that monitor for the
same interval and an enrolment grace period. Send the JSON output to the
observer's log collector to alert on target failures.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import time
from urllib.parse import urlsplit


TARGETS = {
    "portal-web": "https://len.pe.kr/health",
    "crawler-worker": "https://news.len.pe.kr/health",
    "youtube-memo": "https://memo.len.pe.kr/health",
    "book-memo": "https://books.len.pe.kr/health",
}
TIMEOUT = 8
BODY_LIMIT = 16_384


def request(url, *, heartbeat=False):
    command = [
        "curl", "-q", "--silent", "--globoff", "--proto", "=https",
        "--max-time", str(TIMEOUT), "--max-filesize", str(BODY_LIMIT),
        "--limit-rate", str(BODY_LIMIT), "--write-out", "\n%{http_code}",
    ]
    options = {}
    if heartbeat:
        # Keep the heartbeat credential out of the command line and log output.
        command.extend(("--output", "/dev/null", "--config", "-"))
        options["input"] = f'url = "{url}"\n'.encode("ascii")
    else:
        command.extend(("--url", url))
    try:
        result = subprocess.run(
            command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=TIMEOUT + 1, **options,
        )
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except OSError:
        return None, "checker_error"
    if result.returncode:
        return None, "timeout" if result.returncode == 28 else "request_failed"
    body, _, status = result.stdout.rpartition(b"\n")
    if not status.isdigit() or len(status) != 3 or len(body) > BODY_LIMIT:
        return None, "invalid_response"
    return (int(status), body), None


def probe(service, url):
    reply, error = request(url)
    if error:
        return {"result": error}
    status, body = reply
    if status != 200:
        return {"result": "unexpected_http_status", "http_status": status}
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return {"result": "invalid_response", "http_status": status}
    valid = isinstance(payload, dict) and payload.get("service") == service and payload.get("status") == "ok"
    return {"result": "ok" if valid else "unexpected_response", "http_status": status}


def heartbeat_url(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & (stat.S_IRWXG | stat.S_IRWXO)):
            raise ValueError("heartbeat file is not private")
        raw = os.read(descriptor, 4097)
    finally:
        os.close(descriptor)
    if len(raw) > 4096:
        raise ValueError("heartbeat file too large")
    url = raw.decode("ascii").strip()
    parts = urlsplit(url)
    if (not re.fullmatch(r"https://[A-Za-z0-9._~:/?&=%+@!$*(),;\[\]-]+", url)
            or not parts.hostname or parts.username is not None or parts.password is not None):
        raise ValueError("invalid heartbeat URL")
    return url


def run_round(heartbeat, missed, delay):
    observed = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with ThreadPoolExecutor(max_workers=len(TARGETS)) as pool:
        pending = {name: pool.submit(probe, name, url) for name, url in TARGETS.items()}
        targets = {name: future.result() for name, future in pending.items()}
    pulse = "not_configured"
    if heartbeat:
        # A target being down still proves the checker ran successfully.
        reply, error = request(heartbeat, heartbeat=True)
        pulse = error or ("ok" if 200 <= reply[0] < 300 else "unexpected_http_status")
    print(json.dumps({
        "observed_at": observed,
        "missed_intervals": missed,
        "schedule_delay_seconds": round(delay, 3),
        "heartbeat": pulse,
        "targets": targets,
    }), flush=True)
    return all(item["result"] == "ok" for item in targets.values()) and pulse in {"ok", "not_configured"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="probe once and exit with success or failure")
    parser.add_argument("--interval", type=int, default=60, help="probe interval in seconds (30 or more)")
    parser.add_argument("--heartbeat-url-file", type=Path, help="private file with the independent HTTPS ping URL")
    args = parser.parse_args()
    if args.interval < 30:
        parser.error("interval must be at least 30 seconds")
    if not args.once and args.heartbeat_url_file is None:
        parser.error("continuous monitoring requires an independent heartbeat URL file")
    try:
        heartbeat = heartbeat_url(args.heartbeat_url_file) if args.heartbeat_url_file else None
    except (OSError, ValueError):
        parser.error("cannot read a valid private heartbeat URL file")
    scheduled = time.monotonic()
    while True:
        time.sleep(max(0, scheduled - time.monotonic()))
        delay = max(0, time.monotonic() - scheduled)
        missed = int(delay // args.interval)
        healthy = run_round(heartbeat, missed, delay - missed * args.interval)
        if args.once:
            return 0 if healthy else 1
        scheduled += (missed + 1) * args.interval


if __name__ == "__main__":
    raise SystemExit(main())
