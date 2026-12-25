"""Plan Alertmanager notifications without mutating delivery state."""

import hashlib
import json
from typing import Any

from .incident_history import delivery_key


def _alert_fingerprint(alert: dict[str, Any]) -> str:
    fingerprint = alert.get("fingerprint")
    if isinstance(fingerprint, str) and fingerprint:
        return fingerprint
    identity = alert.get("labels") if isinstance(alert.get("labels"), dict) else alert
    digest_input = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return f"derived:{hashlib.sha256(digest_input).hexdigest()}"


def plan_batches(status, alerts, store, now, limit, history=None):
    # A webhook can contain recoveries while the group is still firing.
    unique = {}
    for alert in alerts:
        if isinstance(alert, dict):
            fingerprint = _alert_fingerprint(alert)
            key = delivery_key(history, fingerprint, alert, alert.get("status", status))
            unique[key] = (fingerprint, alert)

    if not unique:
        return [(status, [], [], [])]

    groups = {"firing": [], "resolved": []}
    for key, (fingerprint, alert) in unique.items():
        state = alert.get("status", status)
        previous = store.load(key)
        if previous and previous[0] == state and previous[1] > now:
            continue
        groups[state].append((alert, fingerprint, key))

    batches = []
    for state, entries in groups.items():
        for start in range(0, len(entries), limit):
            chunk = entries[start:start + limit]
            items, fingerprints, keys = zip(*chunk)
            batches.append((state, list(items), fingerprints, keys))
    return batches
