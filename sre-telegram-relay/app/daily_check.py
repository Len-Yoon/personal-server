"""Independent, once-per-KST-day check. Never poll Telegram or run backups."""
from datetime import datetime, timedelta, timezone
import json
import sys
from urllib.parse import urlencode
from urllib.request import urlopen

from . import main as relay
from .weekly_report import KST, backup_snapshot

FIELDS = ("verification_success", "last_verified_timestamp_seconds", "latest_preserved_day_timestamp_seconds",
          "unacknowledged_missing_required_days", "latest_partial", "latest_minor_news_gap")
PREFIX = "slo_observation_archive_"
LABELS = {"relay": "릴레이 응답 실패", "snapshot": "7종 집계 미확인 또는 불일치",
          "receipts": "당일 발송 기록 확인 불가", "archive": "관측 원본 검증 또는 결측 확인 필요",
          "state": "백업·알림 상태 조회 실패", "unexpected": "개별 정상 알림 발송 감지",
          "daily": "정상 일일 보고 발송 감지", "backup": "백업 이상 및 기존 통지 미확인"}


def archive_status(now):
    query = '{__name__=~"' + PREFIX + '(' + '|'.join((*FIELDS, "latest_planned_reboot_gap")) + ')",namespace="monitoring"}'
    url = relay.PROMETHEUS_API_URL + "/api/v1/query?" + urlencode({"query": query})
    with urlopen(url, timeout=10) as response:
        obj = json.loads(response.read(16384))
    if obj.get("status") != "success" or obj.get("warnings") or obj["data"]["resultType"] != "vector":
        raise ValueError("metrics unavailable")
    values = {}
    for row in obj["data"]["result"]:
        name = row["metric"]["__name__"].removeprefix(PREFIX)
        if name in values:
            raise ValueError("ambiguous series")
        values[name] = float(row["value"][1])
    return coverage(now, values)


def coverage(now, values):
    values = values.copy()
    planned = values.pop("latest_planned_reboot_gap", 0)
    if (planned not in (0, 1) or values.keys() != set(FIELDS) or values["verification_success"] != 1
            or not 0 <= now.timestamp() - values["last_verified_timestamp_seconds"] <= 900
            or values["unacknowledged_missing_required_days"] != 0):
        return "unknown"
    expected = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    latest = values["latest_preserved_day_timestamp_seconds"]
    if latest != expected.timestamp():
        if latest == expected.timestamp() - 86400 and now < expected + timedelta(days=1, minutes=45):
            return "pending"
        return "unknown"
    if planned:
        return "planned_reboot" if (values["latest_partial"], values["latest_minor_news_gap"]) == (1, 0) else "unknown"
    return {(0, 0): "complete", (1, 1): "minor", (1, 0): "partial"}.get(
        (values["latest_partial"], values["latest_minor_news_gap"]), "unknown")


def relay_ready():
    with urlopen("http://sre-telegram-relay.monitoring.svc:8080/healthz", timeout=8) as response:
        return response.status == 200 and response.read(32).strip() == b"ok"


def individual_receipts(client, data, name, now):
    today = now.astimezone(KST).date().isoformat()
    if name == "portal":
        item = relay._read_backup_report(client)
        key = relay.CONFIGMAP_BACKUP_DELIVERED_RUN_IDS_KEY
    else:
        item = relay._read_pvc_backup_report(client, name, include_completed_at=True)
        key = relay.PVC_BACKUP_SERVICES[name].state_key
    if not item or item["status"] not in ("completed", "unchanged"):
        raise ValueError("no current completion")
    end = datetime.fromisoformat(item["completed_at"])
    if end.utcoffset() is None or end > now or end.astimezone(KST).date().isoformat() != today:
        raise ValueError("stale completion")
    ids = json.loads(data.get(key, "[]"))
    if not isinstance(ids, list) or not all(isinstance(v, str) for v in ids):
        raise ValueError("invalid history")
    event = item["run_id"] + ("" if name == "portal" else "-completed")
    return key, event, ids


def inspect_reports(client, data, now, results, report):
    today = report["day"]
    receipt = json.loads(data.get("backup_daily_sent", "{}"))
    if not isinstance(receipt, dict):
        raise ValueError("invalid receipt")
    current = receipt.get("day") == today
    if receipt.get("day") == report.get("snapshot_day", today) and receipt.get("results") == dict.fromkeys(relay.DAILY_TARGETS, "verified"):
        if data.get("backup_daily_recovery") != report.get("snapshot_day", today):
            report["issues"].append("daily")
    if report["incomplete"] and not (current and receipt.get("results") == results):
        report["issues"].append("backup")
    for name in ("portal", *relay.PVC_BACKUP_SERVICES):
        if results[name] != "verified":
            continue
        try:
            key, event, ids = individual_receipts(client, data, name, now)
        except Exception:
            if "receipts" not in report["issues"]:
                report["issues"].append("receipts")
            continue
        if event in ids:
            if data.get(key + "_recovery") == event:
                report["recoveries"].append(name)
            else:
                report["unexpected"].append(name)
        report["checked"].append(name)


def inspect(client, now, *, clock=None):
    if now.utcoffset() is None:
        raise ValueError("aware clock required")
    day = now.astimezone(KST).date()
    report = dict(day=day.isoformat(), at=now.astimezone(timezone.utc).isoformat(), issues=[],
                  checked=[], unexpected=[], recoveries=[], incomplete=[], archive="unknown")
    issues = report["issues"]
    try:
        if not relay_ready():
            issues.append("relay")
    except Exception:
        issues.append("relay")
    try:
        report["archive"] = archive_status(now)
    except Exception:
        pass
    if report["archive"] in ("unknown", "partial"):
        issues.append("archive")
    try:
        data = client.get_config_map(relay.RELAY_NAMESPACE, relay.RELAY_STATE_CONFIGMAP)["data"]
        # The tail observer updates on the same five-minute boundary.
        # Compare against the read completion time, not process start.
        if clock is not None:
            now = clock()
        results = relay._daily_results(client, now, report["day"], data.get("backup_tail_v1"))
        report["incomplete"] = [k for k in relay.DAILY_TARGETS if results[k] != "verified"]
        # Before the 09:00 KST rollup, compare yesterday's completed aggregate
        # with its last accepted report. Fully healthy days have no receipt.
        snapshot_day, expected = day, results
        if now.astimezone(KST).hour < 9:
            snapshot_day -= timedelta(days=1)
            expected = dict.fromkeys(relay.DAILY_TARGETS, "verified")
            receipt = json.loads(data.get("backup_daily_sent", "{}"))
            if receipt.get("day") == snapshot_day.isoformat():
                expected = receipt["results"]
        report["snapshot_day"] = snapshot_day.isoformat()
        key, value = next(iter(backup_snapshot(snapshot_day, expected).items()))
        if json.loads(data.get(key, "null")) != json.loads(value):
            issues.append("snapshot")
        try:
            inspect_reports(client, data, now, results, report)
        except Exception:
            issues.append("receipts")
        if report["unexpected"]:
            issues.append("unexpected")
    except Exception:
        issues.append("state")
    return report


def notify(message):
    token = relay._read_configured_secret("TELEGRAM_BOT_TOKEN_FILE")
    chat = relay._read_configured_secret("ALLOWED_CHAT_ID_FILE")
    return relay.TelegramClient(token).send_message(chat, message)


def run(client, now, *, preview, clock=None):
    report = inspect(client, now, clock=clock)
    print(json.dumps(report, separators=(",", ":")), flush=True)
    if preview:
        return int(bool(report["issues"]))
    if not report["issues"]:
        return 0
    lines = ["[N100 자동 점검] " + report["day"]] + [LABELS[k] for k in report["issues"]]
    if "snapshot" in report["issues"] or "daily" in report["issues"]:
        lines.append("집계 기준일 " + report["snapshot_day"])
    for field, title in (("unexpected", "발송 대상 "), ("incomplete", "백업 확인 필요 ")):
        if report[field]:
            lines.append(title + ", ".join(relay.DAILY_TARGETS[k] for k in report[field]))
    return 0 if notify("\n".join(lines)) else 1


if __name__ == "__main__":
    if sys.argv[1:] not in (["--check"], ["--scheduled"]):
        sys.exit(2)
    try:
        def utc_now():
            return datetime.now(timezone.utc)
        sys.exit(run(relay.KubernetesClient(), utc_now(), preview=sys.argv[1] == "--check", clock=utc_now))
    except Exception as exc:
        print("daily_check_failed", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
