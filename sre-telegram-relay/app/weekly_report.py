"""One KST report per week. Only aggregate counts and UTC receipts leave memory."""
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import time
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from .incident_diagnostics import _EXPRESSIONS
from .incident_history import prune_history, weekly_incidents
from .main import DAILY_TARGETS, PROMETHEUS_API_URL, RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP

KST = ZoneInfo("Asia/Seoul")
LOG = logging.getLogger(__name__)
WEEK = timedelta(days=7)
MINUTES = 10080
SAMPLES = 'max(last_over_time(kube_deployment_status_replicas_available{namespace="personal-server",deployment="portal-web"}[1m]))'
METRICS = {
    "seen": f"count_over_time(({SAMPLES})[7d:1m])",
    "ready": f"sum_over_time(({SAMPLES} >= bool 1)[7d:1m])",
    **{key: f"avg_over_time(({_EXPRESSIONS[key]})[7d:15m])" for key in ("cpu", "memory", "disk")},
}
QUERY = " or ".join(f'label_replace(({expr}), "measure", "{key}", "", "")' for key, expr in METRICS.items())


def read_metrics(end):
    params = urlencode({"query": QUERY, "time": int(end.timestamp()), "timeout": "20s"})
    with urlopen(f"{PROMETHEUS_API_URL}/api/v1/query?{params}", timeout=25) as response:
        obj = json.loads(response.read(32768))
    if obj["status"] != "success" or obj.get("warnings") or obj["data"]["resultType"] != "vector":
        raise ValueError("incomplete metrics")
    values = {}
    for row in obj["data"]["result"]:
        key = row["metric"]["measure"]
        if key not in METRICS or key in values:
            raise ValueError("unexpected metric")
        value = float(row["value"][1])
        if math.isfinite(value) and 0 <= value <= (MINUTES if key in ("ready", "seen") else 100):
            values[key] = value
    return values


def backup_snapshot(day, results):
    if set(results) != set(DAILY_TARGETS) or any(
            value not in ("verified", "unknown", "missing") for value in results.values()):
        raise ValueError("invalid backup result")
    return {f"week_backup_{day.weekday()}": json.dumps(
        [day.isoformat(), list(results.values()).count("verified"), list(results.values()).count("missing")])}


def backup_counts(data, last_day):
    verified = missing = 0
    for offset in range(7):
        day = last_day - timedelta(days=offset)
        try:
            stamp, ok, absent = json.loads(data[f"week_backup_{day.weekday()}"])
            if (stamp == day.isoformat() and type(ok) is int and type(absent) is int
                    and min(ok, absent) >= 0 and ok + absent <= 7):
                verified += ok
                missing += absent
        except (ValueError, TypeError, KeyError):
            continue
    return verified, missing, 49 - verified - missing


def render(data, end, values):
    start = end - WEEK
    lines = ["[주간 운영 보고]", f"{start:%Y-%m-%d %H:%M} ~ {end:%Y-%m-%d %H:%M} KST"]
    seen, ready = values.get("seen", 0), values.get("ready", -1)
    if 0 <= ready <= seen and seen > 0 and int(ready) == ready and int(seen) == seen:
        lines.append(f"Portal 복제본 가용률 {ready/seen:.2%} (관측분 기준)")
        lines.append(f"관측 {int(seen):,}분 · 공백 {MINUTES-int(seen):,}분" +
                     (" · 목표 판정 보류" if seen < MINUTES else ""))
    else:
        lines.append("Portal 가용률 · 확인 필요")
    ok, absent, unknown = backup_counts(data, end.date())
    lines.append(f"백업 7종 × 7일 · 완료 {ok} · 완료 기록 없음 {absent} · 확인 불가 {unknown}")
    try:
        began = datetime.fromisoformat(data["week_started_utc"])
        totals = weekly_incidents(data, start, end)
        partial = began > start or totals["truncated"]
        lines.append(f"저장된 내부 경고 발생 {totals['firing']}건 · 복구 {totals['resolved']}건" +
                     (" (부분 집계)" if partial else ""))
        if totals["timed"]:
            lines.append(f"평균 복구 {totals['duration_seconds']/totals['timed']/60:.1f}분 (시각 확인 {totals['timed']}건)")
        if totals["causes"]:
            lines.append("추정 원인 · " + ", ".join(f"{k} {v}건" for k, v in totals["causes"].items()))
    except (KeyError, ValueError, TypeError, OverflowError):
        lines.append("내부 경고 이력 · 확인 필요")
    def pct(key):
        return f"{values[key]:.1f}%" if key in values else "확인 필요"
    lines.append(f"표본 평균 · CPU {pct('cpu')} · 메모리 {pct('memory')} · C: 사용 {pct('disk')}")
    return "\n".join(lines)


class WeeklyReport:
    def __init__(self, client, lock, send):
        self.client, self.lock, self.send = client, lock, send
        self.accepted = None
        self.initialized = False

    def patch(self, fields):
        self.client.patch_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP, fields)

    def record(self, data, day, results):
        fields = backup_snapshot(day, results)
        if any(data.get(k) != value for k, value in fields.items()):
            self.patch(fields)

    def tick(self, now):
        if now.utcoffset() is None:
            raise ValueError("aware clock required")
        local = now.astimezone(KST)
        end = local.replace(hour=9, minute=10, second=0, microsecond=0)
        due = local.weekday() == 0 and local >= end
        if self.initialized and not due:
            return
        with self.lock:
            data = self.client.get_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP).get("data") or {}
            if "week_started_utc" not in data:
                data["week_started_utc"] = now.astimezone(timezone.utc).isoformat()
                self.patch({"week_started_utc": data["week_started_utc"]})
            self.initialized = True
            stamp = end.date().isoformat()
            if not due or data.get("week_sent") == stamp:
                return
            try:
                prune_history(self.client, data, now)
            except Exception as exc:
                LOG.warning("history_prune_failed error_type=%s", type(exc).__name__)
        if self.accepted != stamp:
            try:
                metrics = read_metrics(end)
            except Exception as exc:
                LOG.warning("weekly_metrics_unavailable error_type=%s", type(exc).__name__)
                metrics = {}
            if not self.send(render(data, end, metrics)):
                return
            self.accepted = stamp
        self.patch({"week_sent": stamp})

    def run(self):
        while True:
            try:
                self.tick(datetime.now(timezone.utc))
            except Exception as exc:
                LOG.warning("weekly_report_failed error_type=%s", type(exc).__name__)
            time.sleep(300)
