"""Deliver Alertmanager batches, committing deduplication state only after success."""

import time

from .alert_batches import plan_batches
from .incident_diagnostics import incident_summary


def _needs_summary(state, items):
    if state != "firing":
        return False
    for item in items:
        labels = item.get("labels")
        if not isinstance(labels, dict) or labels.get("alertname") != "HostDiskNotificationTest":
            return True
    return False


def deliver_notifications(
    status, alerts, *, store, limit, ttl, send, logger, format_alert, redact, prometheus,
) -> tuple[int, str]:
    """The caller serializes the entire read/send/save sequence."""
    if any(isinstance(item, dict) and item.get("status", status) not in ("firing", "resolved")
           for item in alerts):
        return 400, "unsupported alert status"

    try:
        batches = plan_batches(status, alerts, store, time.time(), limit)
    except Exception as exc:
        logger.warning("alert_state_read_failed error_type=%s", type(exc).__name__)
        return 503, "delivery failed"

    if not batches:
        return 200, "duplicate suppressed"

    summary = None
    for state, items, fingerprints in batches:
        reply = format_alert(state, items)
        if _needs_summary(state, items):
            if summary is None:
                summary = redact(incident_summary(prometheus))
            reply += "\n\n" + summary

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
            for fingerprint in fingerprints:
                store.save(fingerprint, state, time.time() + ttl)
        except Exception as exc:
            logger.warning("alert_state_write_failed error_type=%s", type(exc).__name__)
            return 503, "delivery failed"
    return 200, reply
