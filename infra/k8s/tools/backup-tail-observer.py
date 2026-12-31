#!/usr/bin/env python3
"""Observe existing backup receipts. Never run a backup or send Telegram directly."""

import argparse
from datetime import datetime, timezone
import json
import os
import re
import subprocess
from zoneinfo import ZoneInfo


KST = ZoneInfo("Asia/Seoul")
UNITS = {
    "trade": "personal-server-trade-results-backup.service",
    "homeops": "personal-server-homeops-ledger-backup.service",
}
RECEIPTS = {
    "trade": r"trade_backup_handoff=PASS date={day}",
    "homeops": (r"homeops_ledger_backup=PASS date={day} mode=(?:uploaded|existing) "
                r"inflight=[0-9]+ completed=[0-9]+ expired=[0-9]+"
                r"(?: ciphertext_sha256=[0-9a-f]{{64}})?"),
}
READ_ERRORS = (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError)


def journal(*args):
    # The same query also works with a volatile system journal (no split user files).
    result = subprocess.run(
        ["journalctl", "--no-pager", "--output=json", *args, f"_UID={os.getuid()}"],
        capture_output=True, check=True, timeout=12,
    )
    if result.stderr:
        raise ValueError("incomplete journal query")
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("bad journal row")
    return rows


def observe(now):
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("aware time required")
    local = now.astimezone(KST)
    day = local.date().isoformat()
    start = int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    end = int(now.timestamp() * 1_000_000)
    state = dict(day=day, observed_at=now.astimezone(timezone.utc).isoformat())
    # A reboot or rotation may erase even a successful run. Never call an empty
    # window a missed backup when no pre-window journal history is readable.
    try:
        history = journal(f"--until=@{start - 1}", "--lines=1", "--output-fields=_UID")
        covered = bool(history and int(history[0]["__REALTIME_TIMESTAMP"]) < start * 1_000_000)
    except READ_ERRORS:
        covered = False
    for service, unit in UNITS.items():
        state[service] = "unknown"
        try:
            rows = journal(f"--since=@{start}", "--lines=100", "--output-fields=MESSAGE",
                           f"_SYSTEMD_USER_UNIT={unit}")
            for row in rows:
                stamp = int(row["__REALTIME_TIMESTAMP"])
                if not start * 1_000_000 <= stamp <= end:
                    raise ValueError("journal clock mismatch")
                if re.fullmatch(RECEIPTS[service].format(day=day), row["MESSAGE"]):
                    state[service] = "verified"
                    break
            else:
                if covered and len(rows) < 100:
                    state[service] = "missing"
        except READ_ERRORS:
            pass
    return state


def publish(state):
    patch = {"data": {"backup_tail_v1": json.dumps(state, separators=(",", ":"))}}
    subprocess.run(
        ["sudo", "-n", "k3s", "kubectl", "--request-timeout=15s", "-n", "monitoring",
         "patch", "configmap", "sre-telegram-relay-state", "--type=merge", "-p", json.dumps(patch)],
        check=True, timeout=25, capture_output=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read local receipts only (default)")
    mode.add_argument("--publish", action="store_true", help="publish the observation to the relay")
    args = parser.parse_args()
    state = observe(datetime.now(timezone.utc))
    print(json.dumps(state, sort_keys=True))
    if args.publish:
        try:
            publish(state)
        except (OSError, subprocess.SubprocessError):
            print("backup_tail_publish=FAIL")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
