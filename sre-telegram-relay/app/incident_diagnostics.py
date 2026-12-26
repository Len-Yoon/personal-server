"""Read a single cluster snapshot without forwarding raw data or delaying delivery indefinitely."""

import json
import math
import threading
from dataclasses import dataclass, field
from urllib.parse import urlencode
from urllib.request import urlopen


_EXPRESSIONS = {
    "cpu": '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))',
    "memory": "100 * max(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
    "disk": (
        '100 * max((1 - personal_server_host_disk_available_bytes{host="windows",volume="C:"}'
        ' / personal_server_host_disk_capacity_bytes{host="windows",volume="C:"})'
        ' and on(host,volume) (personal_server_host_disk_collection_ok{host="windows",volume="C:"} == 1)'
        ' and on(host,volume) ((time() - personal_server_host_disk_sample_timestamp_seconds'
        '{host="windows",volume="C:"} >= 0) <= 2100))'
    ),
    "memory_psi": "100 * max(rate(node_pressure_memory_stalled_seconds_total[5m]))",
    "io_psi": "100 * max(rate(node_pressure_io_stalled_seconds_total[5m]))",
    "restarts": 'sum(increase(kube_pod_container_status_restarts_total{namespace="personal-server"}[15m]))',
}
# Keep webhook labels out of PromQL. Only the exact alerted container can use a result.
_SCOPE = '{namespace=~"personal-server|monitoring",uid!=""}'
_RECENT = (
    f'(increase(kube_pod_container_status_restarts_total{_SCOPE}[15m]) > 0)'
    f' and ((time() - kube_pod_container_status_last_terminated_timestamp{_SCOPE} >= 0) < 900)'
)
_TERMINATIONS = {
    "reason": f'(kube_pod_container_status_last_terminated_reason{_SCOPE} == 1) and ignoring(reason) ({_RECENT})',
    "exit": f'kube_pod_container_status_last_terminated_exitcode{_SCOPE} and ({_RECENT})',
}
QUERY = " or ".join(
    f'label_replace({expr}, "signal", "{key}", "__name__", ".*")'
    for key, expr in (_EXPRESSIONS | _TERMINATIONS).items()
)
_SLOT = threading.BoundedSemaphore(1)
_WAIT_SECONDS = 0.7


_REASONS = {
    "OOMKilled": "메모리 부족으로 강제 종료(OOMKilled)",
    "Error": "오류 종료(Error)",
    "Completed": "정상 종료 후 재시작(Completed)",
    "ContainerCannotRun": "컨테이너 실행 실패",
}


def _identity(labels):
    fields = tuple(labels.get(name) for name in ("namespace", "pod", "uid", "container"))
    if all(isinstance(value, str) and value for value in fields):
        return fields
    return None


@dataclass
class Snapshot:
    metrics: dict[str, float] = field(default_factory=dict)
    terminations: dict[tuple[str, ...], dict[str, str]] = field(default_factory=dict)

    def add_termination(self, labels, signal, value):
        identity = _identity(labels)
        if not identity:
            return
        signals = self.terminations.setdefault(identity, {})
        if signal in signals:
            signals[signal] = ""  # Ambiguous sample
        elif signal == "reason" and value == 1:
            reason = labels.get("reason")
            signals[signal] = _REASONS.get(reason, "") if isinstance(reason, str) else ""
        elif signal == "exit" and value.is_integer() and 0 <= value <= 255:
            signals[signal] = str(int(value))

    def restart_detail(self, labels):
        signals = self.terminations.get(_identity(labels), {})
        reason = signals.get("reason") or "원인 확인 필요"
        code = signals.get("exit")
        return reason + (f" · 종료 코드 {code}" if code else "")


def read_snapshot(api_url: str, timeout: float) -> Snapshot:
    query = urlencode({"query": QUERY, "timeout": "400ms"})
    with urlopen(f"{api_url}/api/v1/query?{query}", timeout=timeout) as response:
        payload = json.loads(response.read(16384))
    if payload.get("status") != "success" or payload.get("warnings"):
        return Snapshot()
    data = payload["data"]
    rows = data["result"]
    if data.get("resultType") != "vector" or not isinstance(rows, list):
        return Snapshot()

    snapshot = Snapshot()
    values = snapshot.metrics
    for row in rows:
        try:
            key = row["metric"]["signal"]
            sample = row["value"]
            if not isinstance(key, str) or not isinstance(sample, list) or len(sample) != 2:
                continue
            if not isinstance(sample[1], str):
                continue
            value = float(sample[1])
        except (KeyError, TypeError, ValueError):
            continue
        if key in _TERMINATIONS:
            snapshot.add_termination(row["metric"], key, value)
            continue
        if key not in _EXPRESSIONS:
            continue
        if key in values:
            return Snapshot()
        if math.isfinite(value) and 0 <= value <= (1_000_000 if key == "restarts" else 100):
            values[key] = value
    return snapshot


def bounded_snapshot(client) -> Snapshot:
    # A socket timeout alone does not bound DNS resolution or trickling responses.
    if not _SLOT.acquire(blocking=False):
        return Snapshot()
    snapshot = Snapshot()

    def fetch():
        nonlocal snapshot
        try:
            snapshot = client.incident_snapshot()
        except Exception:
            # Raw Prometheus errors can contain infrastructure details.
            pass
        finally:
            _SLOT.release()

    worker = threading.Thread(target=fetch, daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _SLOT.release()
        return Snapshot()
    worker.join(_WAIT_SECONDS)
    return Snapshot() if worker.is_alive() else snapshot


PRESSURE_ALERTS = (
    "N100MemoryPressureWarning", "N100DiskIOPressureWarning",
    "N100SwapSurgeWarning", "N100HealthLatencyWarning",
)

# Persist only codes understood by previous relay versions, in their original order.
CAUSES = {
    "cpu": (90, "CPU 과부하"),
    "memory": (90, "메모리 부족"),
    "disk": (90, "디스크 공간 부족"),
    "restarts": (3, "서비스 반복 재시작"),
}


_LIVE_CAUSES = {
    **CAUSES,
    "memory_psi": (2, "메모리 대기 증가"),
    "io_psi": (10, "디스크 입출력 지연"),
}


def hypothesis(codes):
    return "·".join(_LIVE_CAUSES[key][1] for key in codes) + " 가능성" if codes else "확인 필요"


def diagnose(snapshot: Snapshot) -> tuple[str, list[str]]:
    values = snapshot.metrics

    def percent(key):
        return f"{values[key]:.1f}%" if key in values else "확인 필요"

    count = f"약 {values['restarts']:.0f}회" if "restarts" in values else "확인 필요"
    codes = [key for key, (threshold, _) in _LIVE_CAUSES.items() if values.get(key, 0) >= threshold]
    return (
        f"노드 사용률 | CPU(5분) {percent('cpu')} · 메모리 {percent('memory')}\nWindows C: 디스크 사용률 {percent('disk')}\n"
        f"전체 대기율(5분) | 메모리 {percent('memory_psi')} · 입출력 {percent('io_psi')}\n"
        f"서비스 컨테이너 재시작(15분) {count}\n추정 원인: {hypothesis(codes)}"
    ), [code for code in codes if code in CAUSES]


def incident_summary(client) -> str:
    return diagnose(bounded_snapshot(client))[0]
