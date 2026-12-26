"""Bounded incident history for the relay-owned ConfigMap. Never persist webhook text."""

import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .incident_diagnostics import CAUSES, PRESSURE_ALERTS, hypothesis
from .main import RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP

HISTORY_KEY = "incident_history"
MAX_ROWS = 256
MAX_BYTES = 96 * 1024
RETENTION = timedelta(days=14)
SEOUL = ZoneInfo("Asia/Seoul")


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo and 1970 <= dt.year < 9999:
            return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    return None


def _canonical(value):
    dt = _timestamp(value)
    return dt is not None and dt.isoformat() == value


def _read(data):
    if HISTORY_KEY not in data:
        return {"rows": [], "truncated_at": None}
    raw = data[HISTORY_KEY]
    if not isinstance(raw, str) or len(raw.encode()) > MAX_BYTES:
        raise ValueError("invalid history size")
    try:
        history = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("invalid history") from None
    if (not isinstance(history, dict) or set(history) != {"rows", "truncated_at"}
            or (history["truncated_at"] is not None and not _canonical(history["truncated_at"]))
            or not isinstance(history["rows"], list) or len(history["rows"]) > MAX_ROWS):
        raise ValueError("invalid history")
    for row in history["rows"]:
        if (not isinstance(row, dict) or set(row) != {"id", "start", "end", "codes", "estimated"}
                or not isinstance(row["id"], str) or not re.fullmatch("[0-9a-f]{64}", row["id"])
                or type(row["estimated"]) is not bool
                or not isinstance(row["codes"], list)
                or row["codes"] != [code for code in CAUSES if code in row["codes"]]
                or (row["start"] is None and row["end"] is None)
                or any(t is not None and not _canonical(t) for t in (row["start"], row["end"]))
                or (row["start"] and row["end"] and _timestamp(row["start"]) > _timestamp(row["end"]))):
            raise ValueError("invalid history row")
    return history


def _trim(history, now):
    cutoff = now - RETENTION
    if history["truncated_at"] and _timestamp(history["truncated_at"]) <= cutoff:
        history["truncated_at"] = None
    recent = sorted((r for r in history["rows"] if _timestamp(r["end"] or r["start"]) > cutoff),
                    key=lambda r: _timestamp(r["end"] or r["start"]))
    if len(recent) > MAX_ROWS:
        history["truncated_at"] = now.isoformat()
    history["rows"] = recent[-MAX_ROWS:]


def save_history(client, history, now):
    _trim(history, now)
    raw = json.dumps(history, separators=(",", ":"))
    if len(raw.encode()) > MAX_BYTES:
        raise ValueError("oversized history")
    client.patch_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP, {HISTORY_KEY: raw})


def prune_history(client, data, now):
    """Caller holds the relay alert lock through the read and any patch."""
    history = _read(data)
    previous = history.copy()
    now = now.astimezone(timezone.utc)
    _trim(history, now)
    if history != previous:
        save_history(client, history, now)


def _duration(row):
    return int((_timestamp(row["end"]) - _timestamp(row["start"])).total_seconds())


def weekly_incidents(data, start, end):
    """Count starts and ends independently across the half-open report window."""
    history = _read(data)
    causes = Counter()
    total = {"firing": 0, "resolved": 0, "duration_seconds": 0, "timed": 0,
             "truncated": bool(history["truncated_at"] and _timestamp(history["truncated_at"]) >= start)}
    for row in history["rows"]:
        if row["start"] and start <= _timestamp(row["start"]) < end:
            total["firing"] += 1
            causes.update(CAUSES[code][1] for code in row["codes"])
        if row["end"] and start <= _timestamp(row["end"]) < end:
            total["resolved"] += 1
            if row["start"] and not row["estimated"]:
                total["duration_seconds"] += _duration(row)
                total["timed"] += 1
    return dict(total, causes=dict(causes))


def _local(value):
    return _timestamp(value).astimezone(SEOUL).strftime("%Y-%m-%d %H:%M") if value else "확인 필요"


def _recovery(index, row, item):
    labels = item.get("labels")
    pressure = isinstance(labels, dict) and labels.get("alertname") in PRESSURE_ALERTS
    end_label = "경고 해제" if pressure else "복구"
    duration = "확인 필요"
    if row["start"]:
        minutes, seconds = divmod(_duration(row), 60)
        duration = f"{minutes}분 {seconds}초"
    note = " (수신 시각 포함)" if row["estimated"] else ""
    return (
        f"{index}번 발생 {_local(row['start'])} → {end_label} {_local(row['end'])} (KST){note}\n"
        f"소요 {duration} · 발생 당시 추정 원인: {hypothesis(row['codes'])}"
    )


def _match(rows, key, start, end):
    # Fingerprints are reused. Exact source timestamps take precedence over receipt time.
    candidates = [r for r in reversed(rows) if r["id"] == key]
    for row in candidates:
        if start and row["start"] == start.isoformat():
            return row
        if not start and end and row["end"] == end.isoformat():
            return row
    for row in candidates:
        # A delayed recovery can predate a newer firing with the same fingerprint.
        if row["end"] is not None or (end and end < _timestamp(row["start"])):
            continue
        if not start:
            return row
        if row["estimated"] and start <= _timestamp(row["start"]):
            row.update(start=start.isoformat(), estimated=False)
            return row
    return None


def load_history(client, now):
    if not hasattr(client, "get_config_map"):
        return None
    data = client.get_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP).get("data") or {}
    history = _read(data)
    _trim(history, now)
    return history


def delivery_key(history, fingerprint, alert, state):
    """Do not let a late recovery suppress a newer firing or its eventual recovery."""
    if history and state == "resolved":
        end = _timestamp(alert.get("endsAt"))
        key = hashlib.sha256(fingerprint.encode()).hexdigest()
        if end and any(r["id"] == key and not r["end"] and end < _timestamp(r["start"])
                       for r in history["rows"]):
            return f"late:{key}:{end.isoformat()}"
    return fingerprint


def prepare_history(history, state, items, fingerprints, codes, now):
    """Prepare the next snapshot. Commit only after successful delivery."""
    events = [(i, item, key) for i, (item, key) in enumerate(zip(items, fingerprints), 1)
              if not (isinstance(item.get("labels"), dict)
                      and item["labels"].get("alertname") == "HostDiskNotificationTest")]
    if not events or history is None:
        return None, ""
    rows = history["rows"]
    lines = []
    for index, item, fingerprint in events:
        key = hashlib.sha256(fingerprint.encode()).hexdigest()
        start = _timestamp(item.get("startsAt"))
        if start and start > now:
            start = None
        end = _timestamp(item.get("endsAt"))
        if end and (end > now or (start and end < start)):
            end = None
        row = _match(rows, key, start, end if state == "resolved" else None)
        if row is None:
            row = {"id": key, "start": start.isoformat() if start else None,
                   "end": None, "codes": [], "estimated": False}
            if state == "firing":
                row.update(start=(start or now).isoformat(), estimated=start is None, codes=codes)
            rows.append(row)
        if state == "resolved":
            if row["end"] is None:
                row.update(end=(end or now).isoformat(), estimated=row["estimated"] or end is None)
            lines.append(_recovery(index, row, item))
    return history, "\n".join(lines)
