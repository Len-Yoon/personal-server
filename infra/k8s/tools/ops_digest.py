"""Aggregate fixed service logs in memory. Never persist log lines."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

STATE = Path.home() / ".local/state/personal-server-ops"
KUBE = ["sudo", "-n", "k3s", "kubectl", "--request-timeout=12s"]
APPS = ("book-memo", "crawler-worker", "portal-web", "trade-results",
        "trade-results-collection-monitor", "youtube-memo")
DOCKER = ("car-care-worker", "homeops-executor", "system-agent",
          "personal-server-caddy-1", "personal-server-docker-socket-proxy-1")
SERVICES = (*APPS, "sre-telegram-relay", *DOCKER)


def save(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(value, f, sort_keys=True)
    os.replace(f.name, path)


def relay_event(message):
    # Match complete records so an unrelated failure on the same line stays visible.
    match = re.fullmatch(rb"public_watch (?:fallback|github_gap)=(?:True|False) failed_count=([0-9]{1,3})", message)
    if match:
        count = int(match[1])
        return "failed_probes", count, "errors"
    if message.startswith(b"telegram_http_request_failed method=getUpdates "):
        return "poll_request_failures", 1, "warnings"
    if message.startswith(b"telegram_polling_failed "):
        return "poll_cycle_failures", 1, "warnings"
    if message.startswith(b"telegram_http_request_failed method=sendMessage "):
        return "send_request_failures", 1, "errors"
    if message.startswith(b"telegram_delivery_failed "):
        return "delivery_failures", 1, "errors"
    return None


def summarize(raw, start, end, *, service=None):
    lines = raw.splitlines()
    result = dict(lines=0, errors=0, warnings=0, partial=len(lines) >= 500 or len(raw) >= 131072)
    for line in lines:
        try:
            stamp, message = line.split(maxsplit=1)
            when = datetime.fromisoformat(stamp.decode().replace("Z", "+00:00"))
            if start <= when < end:
                result["lines"] += 1
                event = relay_event(message) if service == "sre-telegram-relay" else None
                if event:
                    key, count, severity = event
                    result[key] = result.get(key, 0) + count
                    result[severity] += int(count > 0)
                elif re.search(rb"(?i)(?:^|[^a-z])(fatal|error|failed|exception|panic)(?:$|[^a-z])", message):
                    result["errors"] += 1
                elif re.search(rb"(?i)\bwarn(?:ing)?\b", message):
                    result["warnings"] += 1
        except (ValueError, TypeError):
            result["partial"] = True
    return result


def collect(name, start, end):
    if name in DOCKER:
        cmd = ["docker", "logs", "--timestamps", "--tail=500", "--since", start.isoformat(),
               "--until", end.isoformat(), name]
    else:
        namespace = "personal-server" if name in APPS else "monitoring"
        cmd = [*KUBE, "-n", namespace, "logs", "deployment/" + name, "--timestamps",
               "--since-time=" + start.isoformat(), "--tail=500", "--limit-bytes=131072"]
    try:
        raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             timeout=18, check=True).stdout
        return summarize(raw, start, end, service=name)
    except (OSError, subprocess.SubprocessError):
        return {"missing": True}


def record(now, path):
    end = now.replace(minute=now.minute // 10 * 10, second=0, microsecond=0)
    start = end - timedelta(minutes=10)
    history = json.loads(path.read_text()) if path.exists() else {}
    history = {k: v for k, v in history.items() if end - timedelta(days=7) <= datetime.fromisoformat(k) < end}
    row = {name: collect(name, start, end) for name in SERVICES}
    history[start.isoformat()] = row
    save(path, history)
    return sum(bool(v.get("missing") or v.get("partial")) for v in row.values())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--service", choices=SERVICES)
    parser.add_argument("--hours", choices=range(1, 169), type=int, default=1, metavar="H")
    args = parser.parse_args()
    path = STATE / "logs.json"
    now = datetime.now(timezone.utc)
    if args.collect:
        count = record(now, path)
        print(f"partial_or_missing={count}")
        return 2 if count else 0
    for stamp, row in sorted(json.loads(path.read_text()).items()):
        if datetime.fromisoformat(stamp) >= now - timedelta(hours=args.hours, minutes=10):
            print(stamp, json.dumps(row.get(args.service) if args.service else row))


if __name__ == "__main__":
    raise SystemExit(main())
