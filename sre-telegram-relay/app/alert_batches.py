"""Plan Alertmanager notifications without mutating delivery state."""

import hashlib
import json
from typing import Any


def _alert_fingerprint(alert: dict[str, Any]) -> str:
    fingerprint = alert.get("fingerprint")
    if isinstance(fingerprint, str) and fingerprint:
        return fingerprint
    identity = alert.get("labels") if isinstance(alert.get("labels"), dict) else alert
    digest_input = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return f"derived:{hashlib.sha256(digest_input).hexdigest()}"


def plan_batches(status, alerts, store, now, limit):
    # A webhook can contain recoveries while the group is still firing.
    unique = {}
    for alert in alerts:
        if isinstance(alert, dict):
            unique[_alert_fingerprint(alert)] = alert

    if not unique:
        return [(status, [], [])]

    groups = {"firing": [], "resolved": []}
    for fingerprint, alert in unique.items():
        state = alert.get("status", status)
        previous = store.load(fingerprint)
        if previous and previous[0] == state and previous[1] > now:
            continue
        groups[state].append((fingerprint, alert))

    batches = []
    for state, entries in groups.items():
        for start in range(0, len(entries), limit):
            chunk = entries[start:start + limit]
            batches.append((state, [item for _, item in chunk], [key for key, _ in chunk]))
    return batches
