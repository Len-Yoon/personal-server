"""Read a single cluster snapshot without forwarding raw data or delaying delivery indefinitely."""

import json
import math
import threading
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
QUERY = " or ".join(
    f'label_replace({expr}, "signal", "{key}", "__name__", ".*")'
    for key, expr in _EXPRESSIONS.items()
)
_SLOT = threading.BoundedSemaphore(1)
_WAIT_SECONDS = 0.7


def read_snapshot(api_url: str, timeout: float) -> dict[str, float]:
    query = urlencode({"query": QUERY, "timeout": "400ms"})
    with urlopen(f"{api_url}/api/v1/query?{query}", timeout=timeout) as response:
        payload = json.loads(response.read(16384))
    if payload.get("status") != "success" or payload.get("warnings"):
        return {}
    data = payload["data"]
    rows = data["result"]
    if data.get("resultType") != "vector" or not isinstance(rows, list):
        return {}

    values = {}
    for row in rows:
        try:
            key = row["metric"]["signal"]
            sample = row["value"]
            if key not in _EXPRESSIONS or not isinstance(sample, list) or len(sample) != 2:
                continue
            if not isinstance(sample[1], str):
                continue
            value = float(sample[1])
        except (KeyError, TypeError, ValueError):
            continue
        if key in values:
            return {}
        if math.isfinite(value) and 0 <= value <= (1_000_000 if key == "restarts" else 100):
            values[key] = value
    return values


def _bounded_snapshot(client) -> dict[str, float]:
    # A socket timeout alone does not bound DNS resolution or trickling responses.
    if not _SLOT.acquire(blocking=False):
        return {}
    values = {}

    def fetch():
        try:
            values.update(client.incident_snapshot())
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
        return {}
    worker.join(_WAIT_SECONDS)
    return {} if worker.is_alive() else values


CAUSES = {
    "cpu": (90, "CPU 과부하"),
    "memory": (90, "메모리 부족"),
    "disk": (90, "디스크 공간 부족"),
    "memory_psi": (2, "메모리 대기 증가"),
    "io_psi": (10, "디스크 입출력 지연"),
    "restarts": (3, "서비스 반복 재시작"),
}


def hypothesis(codes):
    return "·".join(CAUSES[key][1] for key in codes) + " 가능성" if codes else "확인 필요"


def diagnose(client) -> tuple[str, list[str]]:
    values = _bounded_snapshot(client)

    def percent(key):
        return f"{values[key]:.1f}%" if key in values else "확인 필요"

    count = f"약 {values['restarts']:.0f}회" if "restarts" in values else "확인 필요"
    codes = [key for key, (threshold, _) in CAUSES.items() if values.get(key, 0) >= threshold]
    return (
        f"노드 사용률 | CPU(5분) {percent('cpu')} · 메모리 {percent('memory')}\nWindows C: 디스크 사용률 {percent('disk')}\n"
        f"전체 대기율(5분) | 메모리 {percent('memory_psi')} · 입출력 {percent('io_psi')}\n"
        f"서비스 컨테이너 재시작(15분) {count}\n추정 원인: {hypothesis(codes)}"
    ), codes


def incident_summary(client) -> str:
    return diagnose(client)[0]
