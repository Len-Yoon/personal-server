"""Deliver Alertmanager batches, committing deduplication state only after success."""

import time
from datetime import datetime, timezone

from .alert_batches import plan_batches
from .incident_diagnostics import bounded_snapshot, diagnose
from .incident_history import load_history, prepare_history, save_history


def _has_incident(items):
    for item in items:
        labels = item.get("labels")
        if not isinstance(labels, dict) or labels.get("alertname") != "HostDiskNotificationTest":
            return True
    return False


def deliver_notifications(
    status, alerts, *, store, limit, ttl, send, logger, format_alert, redact, prometheus, history_client=None,
) -> tuple[int, str]:
    """The caller serializes the entire read/send/save sequence."""
    if any(isinstance(item, dict) and item.get("status", status) not in ("firing", "resolved")
           for item in alerts):
        return 400, "unsupported alert status"

    now = datetime.now(timezone.utc)
    snapshot = None
    try:
        if _has_incident(item for item in alerts if isinstance(item, dict)):
            snapshot = load_history(history_client, now)
    except Exception as exc:
        logger.warning("incident_history_read_failed error_type=%s", type(exc).__name__)

    try:
        batches = plan_batches(status, alerts, store, time.time(), limit, snapshot)
    except Exception as exc:
        logger.warning("alert_state_read_failed error_type=%s", type(exc).__name__)
        return 503, "delivery failed"

    if not batches:
        return 200, "duplicate suppressed"

    diagnostics = None
    summary = None
    codes = []
    for state, items, fingerprints, keys in batches:
        active = state == "firing" and _has_incident(items)
        if active and summary is None:
            diagnostics = bounded_snapshot(prometheus)
            summary, codes = diagnose(diagnostics)
            summary = redact(summary)
        reply = format_alert(state, items, diagnostics if active else None)
        if active:
            reply += "\n\n" + summary

        history = None
        try:
            history, recovery = prepare_history(snapshot, state, items, fingerprints, codes, now)
            if recovery:
                reply += "\n\n" + redact(recovery)
        except Exception as exc:
            logger.warning("incident_history_read_failed error_type=%s", type(exc).__name__)

        if send is not None:
            try:
                delivered = send(reply)
            except Exception as exc:
                logger.warning("alert_delivery_failed error_type=%s", type(exc).__name__)
                return 503, "delivery failed"
            if not delivered:
                logger.warning("alert_delivery_failed reason=callback_rejected")
                return 503, "delivery failed"

        try:
            for key in keys:
                store.save(key, state, time.time() + ttl)
        except Exception as exc:
            logger.warning("alert_state_write_failed error_type=%s", type(exc).__name__)
            return 503, "delivery failed"

        if history is not None:
            try:
                save_history(history_client, history, now)
            except Exception as exc:
                logger.warning("incident_history_write_failed error_type=%s", type(exc).__name__)
    return 200, reply
