"""Internal-only Telegram relay for K3s status and Alertmanager notifications."""

from __future__ import annotations

import hmac
import hashlib
import json
import logging
import os
import re
import ssl
import threading
import time
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler
from typing import Any, Callable, NamedTuple, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


KUBERNETES_API_URL = "https://kubernetes.default.svc"
PROMETHEUS_API_URL = "http://personal-server-monitoring-prometheus.monitoring.svc:9090"
SERVICE_ACCOUNT_DIRECTORY = "/var/run/secrets/kubernetes.io/serviceaccount"
DEFAULT_NAMESPACES = ("monitoring", "personal-server")
RELAY_NAMESPACE = "monitoring"
RELAY_STATE_CONFIGMAP = "sre-telegram-relay-state"
BACKUP_STATUS_CONFIGMAP = "sre-telegram-backup-status"
BOOK_BACKUP_NAMESPACE = "personal-server"
BOOK_BACKUP_STATUS_CONFIGMAP = "book-pvc-backup-state"
YOUTUBE_BACKUP_STATUS_CONFIGMAP = "youtube-pvc-backup-state"
CRAWLER_BACKUP_STATUS_CONFIGMAP = "crawler-pvc-backup-state"
PVC_BACKUP_SEQUENCE_CONFIGMAP = "pvc-backup-sequence-state"
QUARTERLY_AUDIT_STATUS_CONFIGMAP = "sre-telegram-quarterly-audit-status"
MAX_ALERT_ITEMS = 4
MAX_REQUEST_BODY_BYTES = 1_048_576
CONFIGMAP_OFFSET_KEY = "telegram_next_update_id"
CONFIGMAP_ALERT_STATE_KEY = "alert_state"
CONFIGMAP_BACKUP_DELIVERED_RUN_IDS_KEY = "backup_delivered_run_ids"
CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY = "book_backup_delivered_run_ids"
CONFIGMAP_YOUTUBE_BACKUP_DELIVERED_RUN_IDS_KEY = "youtube_backup_delivered_run_ids"
CONFIGMAP_CRAWLER_BACKUP_DELIVERED_RUN_IDS_KEY = "crawler_backup_delivered_run_ids"
CONFIGMAP_PVC_JOB_FAILURE_DELIVERED_IDS_KEY = "pvc_backup_job_failed_ids"
CONFIGMAP_PVC_MISSED_DELIVERED_IDS_KEY = "pvc_backup_missed_ids"
CONFIGMAP_PVC_SEQUENCE_DELIVERED_IDS_KEY = "pvc_backup_sequence_delivered_ids"
CONFIGMAP_PVC_SEQUENCE_ACTIVE_FROM_KEY = "pvc_backup_sequence_active_from"
CONFIGMAP_QUARTERLY_AUDIT_DELIVERED_RUN_IDS_KEY = "quarterly_audit_delivered_run_ids"
MAX_BACKUP_DELIVERED_RUN_IDS = 128
PVC_BACKUP_STALE_AFTER = timedelta(hours=5)
_BACKUP_VIEW_SLOTS = threading.BoundedSemaphore(2)
PVC_BACKUP_WARNING_INTERVAL_SECONDS = 60 * 60
_PVC_BACKUP_WARNING_AT: dict[tuple[str, str, int | None], float] = {}
MAX_QUARTERLY_AUDIT_DELIVERED_RUN_IDS = 128
ALERT_STATE_TTL_SECONDS = 4 * 60 * 60
ALERT_PRESENTATIONS = {
    "N100MemoryPressureWarning": ("N100 메모리 사전 경보", "가용량 15% 미만 또는 전체 대기율 2% 초과가 5분 지속되면 서비스가 지연될 수 있음"),
    "N100DiskIOPressureWarning": ("N100 디스크 입출력 사전 경보", "전체 대기율 10% 초과가 5분 지속되면 읽기와 쓰기가 지연될 수 있음"),
    "N100SwapSurgeWarning": ("N100 스왑 급증 사전 경보", "5분간 스왑 사용량이 256 MiB 넘게 증가한 상태가 2분 지속돼 메모리 압박 확인 필요"),
    "N100HealthLatencyWarning": ("Portal 응답 지연 사전 경보", "최근 5분 상태 점검 20건 이상 중 10% 넘게 0.5초를 초과하는 상태가 2분 지속됨"),
    "N100DiskExhaustionPredicted": ("N100 디스크 공간 소진 예상", "현재 추세가 지속되면 데이터 저장이 실패할 수 있음"),
    "PortalLatencyRegression": ("Portal 응답 속도 저하", "평소보다 화면이 늦게 열릴 수 있음"),
    "PortalObservationGap": ("서비스 관측 공백", "Portal·뉴스·배포 중 일부 상태를 확인할 수 없음"),
    "TradeCollectionMonitorUnavailable": ("거래 수집 감시 응답 없음", "MT4 원본과 서버 반영 시각을 확인할 수 없음"),
    "TradeCollectionApplyStale": ("거래 결과지 서버 반영 지연", "최근 청산 결과의 반영 여부를 확인해야 함"),
    "TradeCollectionSourceStale": ("MT4 원본 갱신 시각 누락 또는 지연", "서버 수집은 응답하지만 MT4의 최근 청산 결과가 누락될 수 있음"),
    "PodRestartIncrease": ("서비스가 반복 재시작됨", "서비스 기능이 불안정할 수 있음"),
    "PortalUnavailable": ("Portal 접속 불가", "웹사이트가 열리지 않을 수 있음"),
    "DeploymentUnavailable": ("서비스 실행 수 부족", "일부 기능이 정상 동작하지 않을 수 있음"),
    "PVCNotBound": ("데이터 저장소 연결 실패", "저장된 데이터에 접근하지 못할 수 있음"),
    "NodeDiskPressure": ("노드 디스크 공간 압박", "데이터 저장과 서비스 실행에 영향을 줄 수 있음"),
    "PVCSpaceLow": ("저장 공간 부족", "데이터 저장이 실패할 수 있음"),
    "HostDiskSpaceLow": ("Windows 호스트 디스크 가용 공간 부족", "호스트의 데이터 저장과 서비스 실행에 영향을 줄 수 있음"),
    "HostDiskMetricsStale": ("Windows 호스트 디스크 수집 중단", "호스트 디스크의 가용 공간을 확인할 수 없음"),
    "HostDiskNotificationTest": ("Windows 호스트 디스크 알림 시험", "알림 전달 확인을 위한 시험이며 운영 장애가 아님"),
    "PrometheusTargetDown": ("상태 수집 대상 응답 없음", "해당 서비스의 상태를 확인하지 못할 수 있음"),
    "NewsCollectionStale": ("뉴스 수집 지연 또는 실패", "최신 뉴스가 갱신되지 않을 수 있음"),
    "PortalHttp5xxErrorRateHigh": ("Portal HTTP 5xx 오류율 높음", "일부 요청이 정상 처리되지 않을 수 있음"),
    "PortalHttpP95LatencyHigh": ("Portal HTTP p95 응답 지연", "Portal 화면 응답이 느릴 수 있음"),
    "PortalSearchDegraded": ("검색 결과 누락 또는 조회 실패 증가", "통합 검색 결과가 불완전할 수 있음"),
    "PortalSearchInstrumentationMissing": ("검색 상태 지표 누락", "검색 품질을 정확히 판단할 수 없음"),
    "ObservationArchiveScrapeMissing": ("관측 보존 검증기의 수집 연결 누락", "관측 원본의 보존 상태를 확인할 수 없음"),
    "ObservationArchiveVerificationUnhealthy": ("관측 원본 검증 실패 또는 지연", "보존 자료의 무결성을 확인할 수 없음"),
    "ObservationArchiveCoveragePartial": ("관측 원본 일부 결측", "해당 일자의 분석 범위가 불완전함"),
    "ObservationArchiveDayMissing": ("필수 일자의 관측 원본 누락", "신뢰성 분석에 필요한 기록이 빠질 수 있음"),
    "ObservationArchiveQuotaNearFull": ("관측 원본의 논리 용량 한도 임박", "다음 관측 원본의 보존이 실패할 수 있음"),
}
ALERT_TARGETS_BY_NAME = {
    "N100MemoryPressureWarning": "N100 메모리",
    "N100DiskIOPressureWarning": "N100 디스크 입출력",
    "N100SwapSurgeWarning": "N100 스왑",
    "N100HealthLatencyWarning": "Portal /health",
    "N100DiskExhaustionPredicted": "N100 디스크",
    "PortalLatencyRegression": "Portal",
    "PortalObservationGap": "서비스 관측",
    "TradeCollectionMonitorUnavailable": "자동매매 결과지",
    "TradeCollectionApplyStale": "자동매매 결과지",
    "TradeCollectionSourceStale": "자동매매 결과지",
    "CarCareBackupFailed": "차량 DB 백업",
    "CarCareBackupMissed": "차량 DB 백업",
    "NewsCollectionStale": "News Hub 뉴스 수집기",
    "PortalUnavailable": "Portal",
    "PortalHttp5xxErrorRateHigh": "Portal",
    "PortalHttpP95LatencyHigh": "Portal",
    "PrometheusTargetDown": "Kubernetes 상태 수집",
    "HostDiskSpaceLow": "Windows 호스트 디스크",
    "HostDiskMetricsStale": "Windows 호스트 디스크",
    "HostDiskNotificationTest": "Windows 호스트 디스크",
    "PortalSearchDegraded": "Portal 검색",
    "PortalSearchInstrumentationMissing": "Portal 검색",
    "ObservationArchiveScrapeMissing": "관측 보존 감시",
    "ObservationArchiveVerificationUnhealthy": "관측 원본 보존",
    "ObservationArchiveCoveragePartial": "관측 원본 보존",
    "ObservationArchiveDayMissing": "관측 원본 보존",
    "ObservationArchiveQuotaNearFull": "관측 원본 보존",
}
WORKLOAD_TARGETS = (
    ("portal-web", "Portal"),
    ("crawler-worker", "News Hub"),
    ("youtube-memo", "YouTube Memo"),
    ("book-memo", "Book Memo"),
)
BACKUP_STATUS_MESSAGES = {
    "completed": "[백업 완료]\n상태: 암호화 백업과 복원 검증을 완료했습니다.\n대상: Portal 데이터",
    "unchanged": "[백업 확인] 변경 없음\n상태: 백업 대상에 변경이 없습니다.\n대상: Portal 데이터",
    "failed": "[백업 실패]\n상태: 백업 실행에 실패했습니다.\n대상: Portal 데이터",
    "restore_failed": "[복원 검증 실패]\n상태: 백업의 복원 검증에 실패했습니다.\n대상: Portal 데이터",
}
PORTAL_RETURN_FAILURE_STAGES = frozenset({
    "portal-readiness", "portal-rollout-timeout", "portal-rollout-command", "portal-health",
})


class _PvcBackupService(NamedTuple):
    configmap: str
    scope: str
    target: str
    state_key: str


PVC_BACKUP_SERVICES = {
    "book": _PvcBackupService(BOOK_BACKUP_STATUS_CONFIGMAP, "book-memo", "Book Memo", CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY),
    "youtube": _PvcBackupService(YOUTUBE_BACKUP_STATUS_CONFIGMAP, "youtube-memo", "YouTube Memo", CONFIGMAP_YOUTUBE_BACKUP_DELIVERED_RUN_IDS_KEY),
    "crawler": _PvcBackupService(CRAWLER_BACKUP_STATUS_CONFIGMAP, "crawler-worker", "News Hub 뉴스 수집기", CONFIGMAP_CRAWLER_BACKUP_DELIVERED_RUN_IDS_KEY),
}
PVC_BACKUP_CRONJOBS = {
    "book": "book-pvc-backup",
    "youtube": "youtube-pvc-backup",
    "crawler": "crawler-pvc-backup",
}
PVC_BACKUP_DAILY_SCHEDULES = {
    "book": ("0 4 * * *", 4, 0),
    "youtube": ("30 8 * * *", 8, 30),
    "crawler": ("0 13 * * *", 13, 0),
}
PVC_BACKUP_MISSED_GRACE = timedelta(minutes=30)
PVC_BACKUP_MISSED_CHECK_INTERVAL_SECONDS = 300
PVC_BACKUP_MONITOR_ACTIVE_FROM_KEY = "pvc_backup_monitor_active_from"
PVC_BACKUP_TIME_ZONE = ZoneInfo("Asia/Seoul")
PVC_BACKUP_SEQUENCE_KEYS = frozenset({"run_date", "status", "current", "updated_at", "results"})
PVC_BACKUP_SEQUENCE_STALE_AFTER = timedelta(hours=4, minutes=15)
PVC_BACKUP_SEQUENCE_SERVICES = ("portal", "book", "youtube", "crawler")
PVC_BACKUP_SEQUENCE_TARGETS = {
    "portal": "Portal", "book": "Book Memo", "youtube": "YouTube Memo",
    "crawler": "News Hub 뉴스 수집기",
}
PVC_BACKUP_MISSED_MESSAGE = (
    "[백업 미실행]\n대상: {target}\n상태: 예정 시각 후 30분이 지났지만 정기 백업 실행이 확인되지 않았습니다."
    "\n영향: 이번 일정의 새 복구 지점을 확인할 수 없습니다. 백업 실행 상태를 확인해 주세요."
)
PVC_BACKUP_JOB_FAILURE_MESSAGE = (
    "[백업 작업 실패]\n대상: {target}\n예약 시각: {scheduled_at} KST\n상태: 예약된 백업 작업이 실패했습니다."
    "\n영향: 이번 실행의 복구 가능성을 확인할 수 없습니다. 서비스 상태와 백업 실행 기록을 확인해 주세요."
)
PVC_BACKUP_STATUS_MESSAGES = {
    "stalled": "[백업 장기 실행]\n대상: {target}\n상태: 백업이 5시간 이상 완료되지 않았습니다.\n영향: 이번 실행의 복구 검증이 확인되지 않았고 서비스 상태 확인이 필요합니다.",
    "failed": "[백업 실패]\n대상: {target}\n상태: 백업 또는 복원 검증에 실패했습니다.\n영향: 이번 실행의 복구 가능성을 확인할 수 없습니다. 서비스 상태도 확인이 필요합니다.",
    "completed": "[백업 완료]\n대상: {target}\n상태: 암호화 백업과 복원 검증을 완료했습니다.",
}
BACKUP_REPORT_KEYS = frozenset({"run_id", "status", "completed_at", "stage"})
PVC_BACKUP_REPORT_KEYS = frozenset({"lock_run_id", "evidence", "run_id", "status", "completed_at", "stage"})
QUARTERLY_AUDIT_REPORT_KEYS = frozenset(
    {"run_id", "status", "completed_at", "health_audit", "backup_check", "recovery_lab"}
)
SLO_SUMMARY_KEYS = frozenset({"slo_evidence", "slo_days_recorded", "slo_days_ok", "slo_days_unobservable"})
SAFE_BACKUP_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SAFE_BOOK_BACKUP_RUN_ID = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9]{1,10}$")
SAFE_K8S_UID = re.compile(r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
SAFE_QUARTERLY_AUDIT_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SAFE_BACKUP_STAGE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
CANONICAL_UTC_TIMESTAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
UTC_ISO8601_TIMESTAMP = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|\+00:00)$"
)
LOGGER = logging.getLogger(__name__)


class TelegramPollingError(RuntimeError):
    """Telegram did not confirm a successful getUpdates response."""


class OffsetStore(Protocol):
    """Stores the next Telegram update ID to consume across restarts."""

    def load(self) -> int | None: ...

    def save(self, offset: int) -> None: ...


class AlertStateStore(Protocol):
    """Stores one alert fingerprint state for a short, bounded period."""

    def load(self, fingerprint: str) -> tuple[str, float] | None: ...

    def save(self, fingerprint: str, status: str, expires_at: float) -> None: ...


class BackupDeliveryStore(Protocol):
    """Persists backup run IDs already delivered to Telegram."""

    def contains(self, run_id: str) -> bool: ...

    def save(self, run_id: str) -> None: ...


class QuarterlyAuditDeliveryStore(Protocol):
    """Persists quarterly audit run IDs confirmed for Telegram delivery deduplication."""

    def contains(self, run_id: str) -> bool: ...

    def save(self, run_id: str) -> None: ...


class MemoryOffsetStore:
    """Small state holder used when a persistent ConfigMap-backed store is injected later."""

    def __init__(self, offset: int | None = None) -> None:
        self._offset = offset

    def load(self) -> int | None:
        return self._offset

    def save(self, offset: int) -> None:
        self._offset = offset


class MemoryAlertStateStore:
    """Small injectable alert state store used across relay instances in tests/runtime."""

    def __init__(self) -> None:
        self._states: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def load(self, fingerprint: str) -> tuple[str, float] | None:
        with self._lock:
            state = self._states.get(fingerprint)
            if state is None:
                return None
            if state[1] <= time.time():
                self._states.pop(fingerprint, None)
                return None
            return state

    def save(self, fingerprint: str, status: str, expires_at: float) -> None:
        with self._lock:
            self._states[fingerprint] = (status, expires_at)


class MemoryBackupDeliveryStore:
    """In-memory backup delivery state for isolated tests only."""

    def __init__(self) -> None:
        self._run_ids: set[str] = set()

    def contains(self, run_id: str) -> bool:
        return run_id in self._run_ids

    def save(self, run_id: str) -> None:
        self._run_ids.add(run_id)


class MemoryQuarterlyAuditDeliveryStore:
    """In-memory quarterly audit delivery state for isolated tests only."""

    def __init__(self) -> None:
        self._run_ids: set[str] = set()

    def contains(self, run_id: str) -> bool:
        return run_id in self._run_ids

    def save(self, run_id: str) -> None:
        self._run_ids.add(run_id)


class KubernetesClient:
    """Read-only in-cluster Kubernetes API client for the relay status summary."""

    def __init__(
        self,
        api_url: str = KUBERNETES_API_URL,
        token_file: str = f"{SERVICE_ACCOUNT_DIRECTORY}/token",
        ca_file: str = f"{SERVICE_ACCOUNT_DIRECTORY}/ca.crt",
        timeout_seconds: int = 10,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._token_file = token_file
        self._ca_file = ca_file
        self._timeout_seconds = timeout_seconds

    def list_nodes(self) -> list[dict[str, Any]]:
        return self._list_items("/api/v1/nodes")

    def list_pods(self, namespace: str) -> list[dict[str, Any]]:
        return self._list_items(f"/api/v1/namespaces/{namespace}/pods")

    def list_deployments(self, namespace: str) -> list[dict[str, Any]]:
        return self._list_items(f"/apis/apps/v1/namespaces/{namespace}/deployments")

    def list_pvcs(self, namespace: str) -> list[dict[str, Any]]:
        return self._list_items(f"/api/v1/namespaces/{namespace}/persistentvolumeclaims")

    def get_config_map(self, namespace: str, name: str) -> dict[str, Any]:
        return self._request_json(f"/api/v1/namespaces/{namespace}/configmaps/{name}")

    def get_cron_job(self, namespace: str, name: str) -> dict[str, Any]:
        return self._request_json(f"/apis/batch/v1/namespaces/{namespace}/cronjobs/{name}")

    def list_jobs(self, namespace: str) -> list[dict[str, Any]]:
        return self._list_items(f"/apis/batch/v1/namespaces/{namespace}/jobs")

    def patch_config_map(self, namespace: str, name: str, data: dict[str, str | None]) -> None:
        self._request_json(
            f"/api/v1/namespaces/{namespace}/configmaps/{name}",
            method="PATCH",
            body={"data": data},
        )

    def _list_items(self, path: str) -> list[dict[str, Any]]:
        payload = self._get_json(path)
        items = payload.get("items")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ValueError("Kubernetes API returned an invalid list response")
        return items

    def _get_json(self, path: str) -> dict[str, Any]:
        return self._request_json(path)

    def _request_json(
        self, path: str, *, method: str = "GET", body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        token = _read_file(self._token_file)
        context = ssl.create_default_context(cafile=self._ca_file)
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        request_body = None
        if body is not None:
            request_body = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/merge-patch+json"
        request = Request(
            f"{self._api_url}{path}",
            data=request_body,
            headers=headers,
            method=method,
        )
        with urlopen(request, timeout=self._timeout_seconds, context=context) as response:
            return _decode_object(response.read())


class ConfigMapOffsetStore:
    """Persists the next Telegram update ID in the relay's dedicated ConfigMap."""

    def __init__(self, k8s_client: KubernetesClient, *, namespace: str, name: str) -> None:
        if namespace != RELAY_NAMESPACE or name != RELAY_STATE_CONFIGMAP:
            raise ValueError("Telegram offset storage must use the dedicated relay ConfigMap")
        self._k8s_client = k8s_client
        self._namespace = namespace
        self._name = name

    def load(self) -> int | None:
        config_map = self._k8s_client.get_config_map(self._namespace, self._name)
        data = config_map.get("data")
        value = data.get(CONFIGMAP_OFFSET_KEY) if isinstance(data, dict) else None
        if value is None:
            return None
        try:
            offset = int(value)
        except (TypeError, ValueError):
            raise ValueError("relay ConfigMap has an invalid Telegram offset") from None
        if offset < 0:
            raise ValueError("relay ConfigMap has a negative Telegram offset")
        return offset

    def save(self, offset: int) -> None:
        if offset < 0:
            raise ValueError("Telegram offset must be non-negative")
        self._k8s_client.patch_config_map(
            self._namespace,
            self._name,
            {CONFIGMAP_OFFSET_KEY: str(offset)},
        )


class ConfigMapAlertStateStore:
    """Persists bounded, secret-free alert fingerprint state in the relay ConfigMap."""

    def __init__(self, k8s_client: KubernetesClient, *, namespace: str, name: str) -> None:
        if namespace != RELAY_NAMESPACE or name != RELAY_STATE_CONFIGMAP:
            raise ValueError("Alert state storage must use the dedicated relay ConfigMap")
        self._k8s_client = k8s_client
        self._namespace = namespace
        self._name = name

    def load(self, fingerprint: str) -> tuple[str, float] | None:
        states = self._read_states()
        record = states.get(_alert_state_key(fingerprint))
        if not isinstance(record, dict):
            return None
        status = record.get("status")
        expires_at = record.get("expires_at")
        if status not in {"firing", "resolved"} or not isinstance(expires_at, (int, float)):
            raise ValueError("relay ConfigMap has invalid alert state")
        if expires_at <= time.time():
            return None
        return status, float(expires_at)

    def save(self, fingerprint: str, status: str, expires_at: float) -> None:
        if status not in {"firing", "resolved"} or expires_at <= 0:
            raise ValueError("invalid alert state")
        states = self._read_states()
        now = time.time()
        states = {
            key: value
            for key, value in states.items()
            if isinstance(value, dict)
            and isinstance(value.get("expires_at"), (int, float))
            and value["expires_at"] > now
        }
        states[_alert_state_key(fingerprint)] = {
            "status": status,
            "expires_at": expires_at,
        }
        self._k8s_client.patch_config_map(
            self._namespace,
            self._name,
            {CONFIGMAP_ALERT_STATE_KEY: json.dumps(states, separators=(",", ":"), sort_keys=True)},
        )

    def _read_states(self) -> dict[str, Any]:
        config_map = self._k8s_client.get_config_map(self._namespace, self._name)
        data = config_map.get("data")
        raw = data.get(CONFIGMAP_ALERT_STATE_KEY) if isinstance(data, dict) else None
        if raw is None:
            return {}
        try:
            states = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise ValueError("relay ConfigMap has invalid alert state data") from None
        if not isinstance(states, dict):
            raise ValueError("relay ConfigMap has invalid alert state data")
        return states


class _ReportState:
    """Keep an open-incident marker in the same patch as the accepted delivery ID."""

    _storage_key: str
    _k8s_client: KubernetesClient

    def has_open_issue(self) -> bool:
        state = self._k8s_client.get_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP)
        return (state.get("data") or {}).get(self._storage_key + "_open") == "1"

    def _delivery_patch(self, run_ids: list[str], issue: bool | None) -> dict[str, str | None]:
        data: dict[str, str | None] = {self._storage_key: json.dumps(run_ids, separators=(",", ":"))}
        if issue is not None:
            data[self._storage_key + "_open"] = "1" if issue else None
        return data


class ConfigMapBackupDeliveryStore(_ReportState):
    """Persists delivered backup run IDs in the relay's existing state ConfigMap."""

    def __init__(self, k8s_client: KubernetesClient, *, namespace: str, name: str,
                 storage_key: str = CONFIGMAP_BACKUP_DELIVERED_RUN_IDS_KEY) -> None:
        if namespace != RELAY_NAMESPACE or name != RELAY_STATE_CONFIGMAP:
            raise ValueError("Backup delivery storage must use the dedicated relay ConfigMap")
        allowed_keys = {
            CONFIGMAP_BACKUP_DELIVERED_RUN_IDS_KEY, CONFIGMAP_PVC_JOB_FAILURE_DELIVERED_IDS_KEY,
            CONFIGMAP_PVC_MISSED_DELIVERED_IDS_KEY, CONFIGMAP_PVC_SEQUENCE_DELIVERED_IDS_KEY,
        } | {spec.state_key for spec in PVC_BACKUP_SERVICES.values()}
        if storage_key not in allowed_keys:
            raise ValueError("Backup delivery storage key is not allowed")
        self._k8s_client = k8s_client
        self._namespace = namespace
        self._name = name
        self._storage_key = storage_key

    def contains(self, run_id: str) -> bool:
        return run_id in self._read_run_ids()

    def save(self, run_id: str, *, issue: bool | None = None) -> None:
        if not SAFE_BACKUP_RUN_ID.fullmatch(run_id):
            raise ValueError("invalid backup run ID")
        run_ids = self._read_run_ids()
        if run_id not in run_ids:
            run_ids.append(run_id)
        run_ids = run_ids[-MAX_BACKUP_DELIVERED_RUN_IDS:]
        patch = self._delivery_patch(run_ids, issue)
        if issue is False:
            patch[self._storage_key + "_recovery"] = run_id
        self._k8s_client.patch_config_map(self._namespace, self._name, patch)

    def _read_run_ids(self) -> list[str]:
        config_map = self._k8s_client.get_config_map(self._namespace, self._name)
        data = config_map.get("data")
        raw = data.get(self._storage_key) if isinstance(data, dict) else None
        if raw is None:
            return []
        try:
            run_ids = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise ValueError("relay ConfigMap has invalid backup delivery state") from None
        if (
            not isinstance(run_ids, list)
            or not all(isinstance(run_id, str) and SAFE_BACKUP_RUN_ID.fullmatch(run_id) for run_id in run_ids)
            or len(set(run_ids)) != len(run_ids)
        ):
            raise ValueError("relay ConfigMap has invalid backup delivery state")
        return run_ids[-MAX_BACKUP_DELIVERED_RUN_IDS:]


class ConfigMapQuarterlyAuditDeliveryStore(_ReportState):
    """Persists delivered quarterly audit IDs separately in the relay ConfigMap."""

    _storage_key = CONFIGMAP_QUARTERLY_AUDIT_DELIVERED_RUN_IDS_KEY

    def __init__(self, k8s_client: KubernetesClient, *, namespace: str, name: str) -> None:
        if namespace != RELAY_NAMESPACE or name != RELAY_STATE_CONFIGMAP:
            raise ValueError("Quarterly audit delivery storage must use the dedicated relay ConfigMap")
        self._k8s_client = k8s_client
        self._namespace = namespace
        self._name = name

    def contains(self, run_id: str) -> bool:
        return run_id in self._read_run_ids()

    def save(self, run_id: str, *, issue: bool | None = None) -> None:
        if not SAFE_QUARTERLY_AUDIT_RUN_ID.fullmatch(run_id):
            raise ValueError("invalid quarterly audit run ID")
        run_ids = self._read_run_ids()
        if run_id not in run_ids:
            run_ids.append(run_id)
        run_ids = run_ids[-MAX_QUARTERLY_AUDIT_DELIVERED_RUN_IDS:]
        self._k8s_client.patch_config_map(
            self._namespace,
            self._name,
            self._delivery_patch(run_ids, issue),
        )

    def _read_run_ids(self) -> list[str]:
        config_map = self._k8s_client.get_config_map(self._namespace, self._name)
        data = config_map.get("data")
        raw = data.get(CONFIGMAP_QUARTERLY_AUDIT_DELIVERED_RUN_IDS_KEY) if isinstance(data, dict) else None
        if raw is None:
            return []
        try:
            run_ids = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            raise ValueError("relay ConfigMap has invalid quarterly audit delivery state") from None
        if (
            not isinstance(run_ids, list)
            or not all(isinstance(run_id, str) and SAFE_QUARTERLY_AUDIT_RUN_ID.fullmatch(run_id) for run_id in run_ids)
            or len(set(run_ids)) != len(run_ids)
        ):
            raise ValueError("relay ConfigMap has invalid quarterly audit delivery state")
        return run_ids[-MAX_QUARTERLY_AUDIT_DELIVERED_RUN_IDS:]


class PrometheusClient:
    """Read-only Prometheus client for active targets and a fixed incident snapshot."""

    def __init__(self, api_url: str = PROMETHEUS_API_URL, timeout_seconds: int = 10) -> None:
        self._api_url = api_url.rstrip("/")
        self._timeout_seconds = timeout_seconds

    def incident_snapshot(self):
        from .incident_diagnostics import read_snapshot

        return read_snapshot(self._api_url, min(self._timeout_seconds, 0.5))

    def active_targets(self) -> list[dict[str, Any]]:
        request = Request(f"{self._api_url}/api/v1/targets", headers={"Accept": "application/json"})
        with urlopen(request, timeout=self._timeout_seconds) as response:
            payload = _decode_object(response.read())
        data = payload.get("data")
        targets = data.get("activeTargets") if isinstance(data, dict) else None
        if not isinstance(targets, list) or not all(isinstance(item, dict) for item in targets):
            raise ValueError("Prometheus returned an invalid target response")
        return targets


def build_status_summary(k8s_client: KubernetesClient, prometheus_client: PrometheusClient) -> str:
    """Return aggregate-only K3s and Prometheus health information."""
    lines = ["[K3s 상태]"]
    reasons: list[str] = []

    try:
        nodes = k8s_client.list_nodes()
        lines.append(_count_line("Node Ready", _count_nodes_ready(nodes), len(nodes)))

        pods_by_namespace = {namespace: k8s_client.list_pods(namespace) for namespace in DEFAULT_NAMESPACES}
        for namespace, pods in pods_by_namespace.items():
            lines.append(_count_line(f"{namespace} Pod Ready", _count_pods_ready(pods), len(pods)))

        deployments = [
            deployment
            for namespace in DEFAULT_NAMESPACES
            for deployment in k8s_client.list_deployments(namespace)
        ]
        lines.append(f"Deployment 미가용: {_count_unavailable_deployments(deployments)}")

        pvcs = [pvc for namespace in DEFAULT_NAMESPACES for pvc in k8s_client.list_pvcs(namespace)]
        lines.append(_count_line("PVC Bound", _count_bound_pvcs(pvcs), len(pvcs)))

        if (
            _count_nodes_ready(nodes) != len(nodes)
            or any(_count_pods_ready(pods) != len(pods) for pods in pods_by_namespace.values())
            or _count_unavailable_deployments(deployments) > 0
            or _count_bound_pvcs(pvcs) != len(pvcs)
        ):
            reasons.append("일부 대상 비정상")
    except (OSError, URLError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        reasons.append("K3s API 조회 실패")

    try:
        targets = prometheus_client.active_targets()
        up_targets = sum(target.get("health") == "up" for target in targets)
        lines.append(_count_line("Prometheus UP", up_targets, len(targets)))
        if up_targets != len(targets):
            reasons.append("일부 대상 비정상")
    except (OSError, URLError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        reasons.append("Prometheus 조회 실패")

    for reason in dict.fromkeys(reasons):
        lines.append(reason)
    return "\n".join(lines)


class RelayService:
    """Authorizes Telegram commands and Alertmanager webhooks without remediation actions."""

    def __init__(
        self,
        *,
        allowed_chat_id: str = "",
        alertmanager_auth_token: str = "",
        k8s_client: KubernetesClient,
        prometheus_client: PrometheusClient,
        offset_store: OffsetStore | None = None,
        alert_state_store: AlertStateStore | None = None,
        backup_delivery_store: BackupDeliveryStore | None = None,
        book_backup_delivery_store: BackupDeliveryStore | None = None,
        youtube_backup_delivery_store: BackupDeliveryStore | None = None,
        crawler_backup_delivery_store: BackupDeliveryStore | None = None,
        job_failure_delivery_store: BackupDeliveryStore | None = None,
        missed_schedule_delivery_store: BackupDeliveryStore | None = None,
        sequence_delivery_store: BackupDeliveryStore | None = None,
        quarterly_audit_delivery_store: QuarterlyAuditDeliveryStore | None = None,
        issues_only: bool = False,
        alert_callback: Callable[[str], bool] | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._allowed_chat_id = str(allowed_chat_id)
        self._alertmanager_auth_token = alertmanager_auth_token
        self._k8s_client = k8s_client
        self._prometheus_client = prometheus_client
        self._offset_store = offset_store or MemoryOffsetStore()
        self._alert_state_store = alert_state_store or MemoryAlertStateStore()
        self._backup_delivery_store = backup_delivery_store
        self._pvc_backup_delivery_stores = (
            ("book", book_backup_delivery_store),
            ("youtube", youtube_backup_delivery_store),
            ("crawler", crawler_backup_delivery_store),
        )
        self._job_failure_delivery_store = job_failure_delivery_store
        self._missed_schedule_delivery_store = missed_schedule_delivery_store
        self.weekly_report = None
        self._daily_check_after = 0.0
        self._pending_daily: dict[str, str] | None = None
        self._sequence_delivery_store = sequence_delivery_store
        self._sequence_delivery_lock = threading.Lock()
        self._missed_schedule_lock = threading.Lock()
        self._last_missed_schedule_check: float | None = None
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._quarterly_audit_delivery_store = quarterly_audit_delivery_store
        self._issues_only = issues_only
        self._alert_state_lock = threading.Lock()
        self._backup_delivery_lock = threading.Lock()
        self._pvc_backup_delivery_lock = threading.Lock()
        self._job_failure_delivery_lock = threading.Lock()
        self._quarterly_audit_delivery_lock = threading.Lock()
        self._alert_callback = alert_callback
        self._healthy = True

    def handle_update(self, update: dict[str, Any]) -> str | None:
        if self.is_update_processed(update):
            return None

        message = update.get("message")
        reply: str | None = None
        if isinstance(message, dict):
            chat = message.get("chat")
            chat_id = chat.get("id") if isinstance(chat, dict) else None
            text = message.get("text")
            if str(chat_id) == self._allowed_chat_id and text == "/상태":
                reply = build_status_summary(self._k8s_client, self._prometheus_client)

        return self._redact(reply) if reply else None

    def current_offset(self) -> int | None:
        return self._offset_store.load()

    def is_update_processed(self, update: dict[str, Any]) -> bool:
        update_id = update.get("update_id")
        if not isinstance(update_id, int):
            return False
        saved_offset = self._offset_store.load()
        return saved_offset is not None and update_id < saved_offset

    def acknowledge_update(self, update: dict[str, Any]) -> None:
        update_id = update.get("update_id")
        if not isinstance(update_id, int) or update_id < 0:
            return
        saved_offset = self._offset_store.load()
        next_offset = update_id + 1
        if saved_offset is None or next_offset > saved_offset:
            self._offset_store.save(next_offset)

    def is_healthy(self) -> bool:
        return self._healthy

    def mark_unhealthy(self) -> None:
        self._healthy = False

    def mark_healthy(self) -> None:
        self._healthy = True

    def _report_receipt(self, store: BackupDeliveryStore | QuarterlyAuditDeliveryStore,
                        event_id: str, *, issue: bool) -> Callable[[], None] | None:
        """Return a post-send commit only for a new issue or its first verified recovery."""
        if not self._issues_only:
            return None if store.contains(event_id) else lambda: store.save(event_id)
        if not isinstance(store, (ConfigMapBackupDeliveryStore, ConfigMapQuarterlyAuditDeliveryStore)):
            raise ValueError("issue-only reports require persistent delivery state")
        if not issue and not store.has_open_issue():
            return None
        if store.contains(event_id):
            # Upgrade only a still-current, previously delivered issue. Never
            # replay the notification or reopen an older receipt after recovery.
            if issue and not store.has_open_issue() and store._read_run_ids()[-1:] == [event_id]:
                store.save(event_id, issue=True)
            return None
        return lambda: store.save(event_id, issue=issue)

    def deliver_backup_report(self, send_message: Callable[[str, str], bool]) -> bool:
        """Send one validated backup report and persist its run ID after delivery."""
        if self._backup_delivery_store is None:
            return True
        with self._backup_delivery_lock:
            report = _read_backup_report(self._k8s_client)
            if report is None:
                return True
            commit = self._report_receipt(self._backup_delivery_store, report["run_id"],
                                          issue=report["status"] not in {"completed", "unchanged"})
            if commit is None:
                return True
            message = _format_backup_report_message(report)
            if not send_message(self._allowed_chat_id, message):
                return False
            _log_notification_delivery_receipt("portal_backup", report, message)
            commit()
            return True

    def deliver_pvc_backup_reports(self, send_message: Callable[[str, str], bool]) -> bool:
        """Send fixed-workload results with persisted dedupe, without exposing raw evidence."""
        with self._pvc_backup_delivery_lock:
            for service, store in self._pvc_backup_delivery_stores:
                if store is None:
                    continue
                report = _read_pvc_backup_report(self._k8s_client, service)
                if report is None:
                    continue
                event_id = f"{report['run_id']}-{report['status']}"
                commit = self._report_receipt(store, event_id, issue=report["status"] != "completed")
                if commit is None:
                    continue
                target = PVC_BACKUP_SERVICES[service].target
                message = PVC_BACKUP_STATUS_MESSAGES[report["status"]].format(target=target)
                if not send_message(self._allowed_chat_id, message):
                    return False
                commit()
        return True

    def deliver_pvc_backup_job_failures(self, send_message: Callable[[str, str], bool]) -> bool:
        """Report terminal failures for Jobs owned by three fixed CronJobs."""
        if self._job_failure_delivery_store is None:
            return True
        with self._job_failure_delivery_lock:
            for service, job_uid, scheduled_at in _read_pvc_backup_job_failures(self._k8s_client):
                event_id = f"{service}-{job_uid}-failed"
                if self._job_failure_delivery_store.contains(event_id):
                    continue
                target = PVC_BACKUP_SERVICES[service].target
                message = PVC_BACKUP_JOB_FAILURE_MESSAGE.format(target=target, scheduled_at=scheduled_at)
                if not send_message(self._allowed_chat_id, message):
                    return False
                self._job_failure_delivery_store.save(event_id)
        return True

    def deliver_pvc_backup_missed_schedules(self, send_message: Callable[[str, str], bool]) -> bool:
        """Report an active daily backup schedule with no recorded start after its grace period."""
        if self._missed_schedule_delivery_store is None:
            return True
        with self._missed_schedule_lock:
            checked_at = time.monotonic()
            if (self._last_missed_schedule_check is not None
                    and checked_at - self._last_missed_schedule_check < PVC_BACKUP_MISSED_CHECK_INTERVAL_SECONDS):
                return True
            now = self._now_fn()
            active_from = _backup_monitor_active_from(self._k8s_client, now)
            for service, due_date in _read_pvc_backup_missed_schedules(self._k8s_client, now, active_from):
                event_id = f"{service}-{due_date}-missed"
                if self._missed_schedule_delivery_store.contains(event_id):
                    continue
                message = PVC_BACKUP_MISSED_MESSAGE.format(target=PVC_BACKUP_SERVICES[service].target)
                if not send_message(self._allowed_chat_id, message):
                    return False
                self._missed_schedule_delivery_store.save(event_id)
            self._last_missed_schedule_check = checked_at
        return True

    def deliver_daily_backup_check(self, send_message: Callable[[str, str], bool]) -> bool:
        """Run only on the polling thread. Retry accepted receipts without resending."""
        if self._sequence_delivery_store is None or time.monotonic() < self._daily_check_after:
            return True
        now = self._now_fn()
        if now.utcoffset() is None:
            raise ValueError("daily check requires timezone-aware time")
        local = now.astimezone(PVC_BACKUP_TIME_ZONE)
        if local.hour < 9:
            return True
        self._daily_check_after = time.monotonic() + 300
        today = local.date().isoformat()
        state = self._k8s_client.get_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP)
        data = state.get("data") or {}
        start = data.get("backup_daily_from")
        if start is None:
            self._pending_daily = None
            return True
        if date.fromisoformat(start).isoformat() != start:
            raise ValueError("invalid daily activation")
        if start > today:
            return True
        results = _daily_results(self._k8s_client, now, today, data.get("backup_tail_v1"))
        if self.weekly_report is not None:
            try:
                self.weekly_report.record(data, local.date(), results)
            except Exception as exc:
                LOGGER.warning("weekly_backup_snapshot_failed error_type=%s", type(exc).__name__)
        raw = (self._pending_daily or data).get("backup_daily_sent", "")
        try:
            previous = json.loads(raw) if isinstance(raw, str) and len(raw) <= 512 and raw else {}
            if (not isinstance(previous, dict) or not isinstance(previous.get("results"), dict)
                    or set(previous["results"]) != set(DAILY_TARGETS)
                    or any(v not in ("verified", "unknown", "missing") for v in previous["results"].values())):
                previous = {}
        except ValueError:
            previous = {}
        snapshot = {"day": today, "results": results}
        prior = previous.get("results", {})
        if snapshot == previous or all(v == "verified" for v in (*results.values(), *prior.values())):
            if self._pending_daily is not None:
                self._save_daily_receipt()
            return True
        if not send_message(self._allowed_chat_id, _daily_message(today, results, prior)):
            return False
        self._pending_daily = {"backup_daily_sent": json.dumps(snapshot, separators=(",", ":"))}
        if self._issues_only and all(v == "verified" for v in results.values()) and any(
                v != "verified" for v in prior.values()):
            self._pending_daily["backup_daily_recovery"] = today
        self._save_daily_receipt()
        return True

    def _save_daily_receipt(self):
        self._k8s_client.patch_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP, self._pending_daily)
        self._pending_daily = None

    def deliver_pvc_backup_sequence_alerts(self, send_message: Callable[[str, str], bool]) -> bool:
        """Alert on the host sequence start and failures outside service runners."""
        if self._sequence_delivery_store is None:
            return True
        with self._sequence_delivery_lock:
            now = self._now_fn()
            if now.tzinfo is None or now.utcoffset() is None:
                raise ValueError("sequence check requires timezone-aware time")
            local_now = now.astimezone(PVC_BACKUP_TIME_ZONE)
            today = local_now.date().isoformat()
            state = _read_pvc_backup_sequence_state(self._k8s_client)
            recorded_active_from = _read_pvc_backup_sequence_active_from(self._k8s_client)
            deactivated = state is not None and state["deactivated_at"] is not None
            if deactivated:
                if recorded_active_from is not None:
                    self._k8s_client.patch_config_map(
                        RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP,
                        {CONFIGMAP_PVC_SEQUENCE_ACTIVE_FROM_KEY: None},
                    )
            events: list[tuple[str, str]] = []
            run_date: str | None = state["run_date"] if deactivated else None
            if not deactivated:
                state_active_from = state["active_from"] if state is not None else None
                active_from = state_active_from if state_active_from is not None else recorded_active_from
                if active_from is not None and active_from != recorded_active_from:
                    self._k8s_client.patch_config_map(
                        RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP,
                        {CONFIGMAP_PVC_SEQUENCE_ACTIVE_FROM_KEY: active_from.isoformat()},
                    )
                if active_from is None or local_now.date() < active_from:
                    return True
                if state is None or state["active_from"] is None:
                    events.append((f"{today}-sequence-state-missing", (
                        "[순차 백업 상태 확인 불가]\n대상: 정기 PVC 백업\n상태: 활성화된 백업의 상태 기록을 확인할 수 없습니다."
                        "\n영향: 오늘의 백업 진행과 복구 지점을 확인할 수 없습니다."
                    )))
                elif state["run_date"] != today:
                    if (local_now.hour, local_now.minute) >= (3, 0):
                        events.append((f"{today}-sequence-missed", (
                            "[백업 미실행]\n대상: 정기 PVC 백업\n상태: 03:00 KST까지 오늘의 정기 백업 시작이 확인되지 않았습니다."
                            "\n영향: 오늘의 새 복구 지점을 확인할 수 없습니다."
                        )))
                else:
                    run_date = today
            if run_date is not None and state is not None:
                for service, result in state["results"].items():
                    if result == "retention_failed":
                        target = PVC_BACKUP_SEQUENCE_TARGETS[service]
                        events.append((f"{run_date}-{service}-sequence-result", (
                            f"[백업 정리 실패]\n대상: {target}\n상태: 새 백업·복원 검증은 성공했으나 오래된 백업 정리에 실패했습니다."
                        )))
                        continue
                    if (result != "failed_before_runner"
                            and not (result == "skipped" and state["status"] == "completed")):
                        continue
                    target = PVC_BACKUP_SEQUENCE_TARGETS[service]
                    status = "실행 전 실패" if result == "failed_before_runner" else "건너뜀"
                    events.append((f"{run_date}-{service}-sequence-result", (
                        f"[백업 {status}]\n대상: {target}\n상태: 순차 백업에서 {status} 처리되었습니다."
                        "\n영향: 이번 실행의 새 복구 지점을 확인할 수 없습니다."
                    )))
                if state["status"] == "blocked":
                    current = state["current"]
                    target = PVC_BACKUP_SEQUENCE_TARGETS.get(current, "정기 PVC 백업")
                    events.append((f"{run_date}-{current}-sequence-blocked", (
                        f"[순차 백업 중단]\n대상: {target}\n상태: 순차 백업이 중단되었습니다."
                        "\n영향: 남은 대상의 이번 실행 결과를 확인할 수 없습니다."
                    )))
                elif (not deactivated and state["status"] == "running"
                      and now.astimezone(timezone.utc) - state["updated_at"] >= PVC_BACKUP_SEQUENCE_STALE_AFTER):
                    current = state["current"]
                    target = PVC_BACKUP_SEQUENCE_TARGETS.get(current, "정기 PVC 백업")
                    events.append((f"{run_date}-{current}-sequence-stalled", (
                        f"[순차 백업 장기 정지]\n대상: {target}\n상태: 순차 백업 상태가 4시간 15분 이상 갱신되지 않았습니다."
                        "\n영향: 이번 실행의 복구 검증 결과를 확인할 수 없습니다."
                    )))
            for event_id, message in events:
                if self._sequence_delivery_store.contains(event_id):
                    continue
                if not send_message(self._allowed_chat_id, message):
                    return False
                self._sequence_delivery_store.save(event_id)
        return True

    def deliver_quarterly_audit_report(self, send_message: Callable[[str, str], bool]) -> bool:
        """Send one audit report and persist its ID only after Telegram confirms delivery."""
        if self._quarterly_audit_delivery_store is None:
            return True
        with self._quarterly_audit_delivery_lock:
            report = _read_quarterly_audit_report(self._k8s_client)
            if report is None:
                return True
            issue = report["status"] != "passed" or report.get("slo_evidence", "passed") != "passed"
            commit = self._report_receipt(self._quarterly_audit_delivery_store, report["run_id"], issue=issue)
            if commit is None:
                return True
            try:
                message = _format_quarterly_audit_message(report)
                delivered = send_message(self._allowed_chat_id, message)
            except Exception as exc:
                self.mark_unhealthy()
                LOGGER.warning(
                    "quarterly_audit_delivery_failed error_type=%s",
                    type(exc).__name__,
                )
                return False
            if not delivered:
                self.mark_unhealthy()
                LOGGER.warning("quarterly_audit_delivery_failed reason=send_message_rejected")
                return False
            _log_notification_delivery_receipt("quarterly_audit", report, message)
            try:
                commit()
            except Exception as exc:
                self.mark_unhealthy()
                LOGGER.warning(
                    "quarterly_audit_delivery_state_save_failed error_type=%s",
                    type(exc).__name__,
                )
                return False
            return True

    def handle_alert(self, payload: dict[str, Any], authorization: str) -> tuple[int, str]:
        expected_authorization = f"Bearer {self._alertmanager_auth_token}"
        if not self._alertmanager_auth_token or not hmac.compare_digest(authorization, expected_authorization):
            return 401, "unauthorized"

        status = payload.get("status")
        if status not in ("firing", "resolved"):
            return 400, "unsupported alert status"

        alerts = payload.get("alerts")
        if not isinstance(alerts, list):
            return 400, "invalid alert payload"

        from .alert_notifications import deliver_notifications

        with self._alert_state_lock:
            result = deliver_notifications(
                status, alerts, store=self._alert_state_store, limit=MAX_ALERT_ITEMS,
                ttl=ALERT_STATE_TTL_SECONDS, send=self._alert_callback, logger=LOGGER,
                format_alert=self._format_alert, redact=self._redact,
                prometheus=self._prometheus_client, history_client=self._k8s_client,
            )
            if result[0] == 503:
                self.mark_unhealthy()
            return result

    def _format_alert(self, status: str, alerts: list[Any], diagnostics=None) -> str:
        from .incident_diagnostics import PRESSURE_ALERTS

        heading = "[장애 감지]" if status == "firing" else "[복구 확인]"

        def only_alert(name: str) -> bool:
            return bool(alerts) and all(
                isinstance(alert, dict) and isinstance(alert.get("labels"), dict)
                and alert["labels"].get("alertname") == name
                for alert in alerts
            )

        if only_alert("HostDiskNotificationTest"):
            heading = "[알림 시험]" if status == "firing" else "[알림 시험 종료]"
        elif only_alert("NewsCollectionStale"):
            heading = "[뉴스 수집 지연]" if status == "firing" else "[뉴스 수집 경고 해제]"
        entries: list[str] = []
        for alert in alerts[:MAX_ALERT_ITEMS]:
            if not isinstance(alert, dict):
                continue
            labels = alert.get("labels")
            safe_labels = labels if isinstance(labels, dict) else {}
            alert_name = safe_labels.get("alertname")
            presentation = ALERT_PRESENTATIONS.get(alert_name) if isinstance(alert_name, str) else None
            problem, impact = presentation or ("운영 상태 경고", "상태 확인이 필요합니다.")
            target = _format_alert_target(safe_labels, alert_name)
            if alert_name in PRESSURE_ALERTS and status == "resolved":
                heading = "[경고 해제]"
                state = "경고 조건이 해제됐습니다. 지표 수집 상태 확인 필요"
            elif alert_name == "HostDiskNotificationTest":
                state = "알림 전송 경로를 시험 중입니다." if status == "firing" else "알림 시험이 종료되었습니다."
            elif alert_name == "NewsCollectionStale":
                state = (
                    "다음 수집 상태를 확인 중입니다."
                    if status == "firing" else "수집 지연 경고 조건이 해제됐습니다."
                )
            else:
                state = "상태를 확인 중입니다." if status == "firing" else "정상으로 돌아왔습니다."
            lines = [f"문제: {problem}", f"영향: {impact}", f"대상: {target}", f"상태: {state}"]
            if alert_name == "PodRestartIncrease" and diagnostics is not None:
                lines.append("최근 15분 마지막 종료: " + diagnostics.restart_detail(safe_labels))
            entries.append("\n".join(lines))
        if not entries:
            entries.append("문제: 운영 상태 경고\n대상: 확인 대상 없음\n상태: 자동 확인이 필요합니다.")
        suffix = f"\n\n총 {len(alerts)}건" if len(alerts) > len(entries) else ""
        return self._redact(f"{heading}\n" + "\n\n".join(entries) + suffix)

    def _redact(self, value: str | None) -> str:
        if value is None:
            return ""
        redacted = value
        for sensitive_value in (self._alertmanager_auth_token,):
            if sensitive_value:
                redacted = redacted.replace(sensitive_value, "[비공개]")
        return redacted


class PollRateLimit(TelegramPollingError):
    def __init__(self, seconds: int):
        super().__init__("Telegram poll rate limited")
        self.seconds = seconds


class TelegramClient:
    """Minimal Telegram Bot API client used only for outbound long polling and replies."""

    def __init__(self, token: str, timeout_seconds: int = 30) -> None:
        self._token = token
        self._timeout_seconds = timeout_seconds

    def get_updates(self, offset: int | None) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": 25}
        if offset is not None:
            payload["offset"] = offset
        response = self._post("getUpdates", payload)
        if not isinstance(response, dict) or response.get("ok") is not True:
            raise TelegramPollingError("Telegram getUpdates failed")
        result = response.get("result")
        if not isinstance(result, list) or not all(isinstance(item, dict) for item in result):
            raise TelegramPollingError("Telegram getUpdates returned an invalid result")
        return result

    def send_message(self, chat_id: str, text: str) -> bool:
        response = self._post("sendMessage", {"chat_id": chat_id, "text": text})
        return bool(isinstance(response, dict) and response.get("ok"))

    def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        request = Request(
            f"https://api.telegram.org/bot{self._token}/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        for attempt in range(2):
            try:
                with urlopen(request, timeout=self._timeout_seconds) as response:
                    return _decode_object(response.read())
            except (OSError, URLError, ValueError) as exc:
                delay = 1
                transient = isinstance(exc, OSError)
                if isinstance(exc, HTTPError):
                    transient = 500 <= exc.code < 600
                    with exc:
                        if exc.code == 429 and method == "getUpdates":
                            try:
                                body = _decode_object(exc.read(8192))
                                wait = body["parameters"]["retry_after"]
                                if type(wait) is int and wait > 0:
                                    raise PollRateLimit(min(wait, 86400)) from None
                            except (OSError, ValueError, KeyError, TypeError):
                                pass
                LOGGER.warning("telegram_http_request_failed method=%s error_type=%s",
                               method, type(exc).__name__)
                if attempt or method != "getUpdates" or not transient:
                    return None
                time.sleep(delay)
        return None


def _format_alert_target(labels: dict[str, Any], alert_name: Any) -> str:
    """Return only an allow-listed user-facing service name for Telegram."""
    if isinstance(alert_name, str) and alert_name in ALERT_TARGETS_BY_NAME:
        return ALERT_TARGETS_BY_NAME[alert_name]

    label_values = (
        value.lower()
        for value in labels.values()
        if isinstance(value, str)
    )
    for value in label_values:
        for workload_name, target_name in WORKLOAD_TARGETS:
            if workload_name in value:
                return target_name

    if any(
        isinstance(labels.get(key), str) and labels[key]
        for key in ("namespace", "deployment", "pod", "persistentvolumeclaim", "job", "instance")
    ):
        return "K3s 운영 구성 요소"
    return "확인 대상 없음"


def handle_http_request(
    relay: RelayService,
    *,
    method: str,
    path: str,
    authorization: str = "",
    content_length: str | None = None,
    body: bytes = b"",
) -> tuple[int, bytes]:
    """Apply the relay's HTTP contract independently from the socket server."""
    if method == "GET" and path == "/healthz":
        return (200, b"ok\n") if relay.is_healthy() else (503, b"unavailable\n")
    if method == "GET" and path == "/backup-status":
        if not _BACKUP_VIEW_SLOTS.acquire(blocking=False):
            return 503, b'{"detail":"backup status unavailable"}'
        try:
            return 200, json.dumps(service_backup_summaries(relay._k8s_client)).encode("utf-8")
        except Exception:
            return 503, b'{"detail":"backup status unavailable"}'
        finally:
            _BACKUP_VIEW_SLOTS.release()
    if method != "POST" or path != "/alertmanager":
        return 404, b"not found\n"

    invalid_response = _invalid_body_response(content_length)
    if invalid_response is not None:
        return invalid_response
    if len(body) != int(content_length):
        return 400, b"invalid alert payload\n"
    try:
        payload = _decode_object(body)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        return 400, b"invalid alert payload\n"
    try:
        status, response = relay.handle_alert(payload, authorization)
    except Exception:
        return 500, b"internal error\n"
    return status, f"{response}\n".encode("utf-8")


def create_http_handler(relay: RelayService) -> type[BaseHTTPRequestHandler]:
    """Create the private HTTP boundary used by the relay's ClusterIP Service."""

    class RelayRequestHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            status, body = handle_http_request(relay, method="GET", path=self.path)
            self._respond(status, body, "application/json; charset=utf-8" if self.path == "/backup-status" else "text/plain; charset=utf-8")

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/alertmanager":
                status, body = handle_http_request(relay, method="POST", path=self.path)
                self._respond(status, body, "text/plain; charset=utf-8")
                return
            content_length = self.headers.get("Content-Length")
            invalid_response = _invalid_body_response(content_length)
            if invalid_response is not None:
                status, body = invalid_response
                self._respond(status, body, "text/plain; charset=utf-8")
                return
            body_size = int(content_length)
            status, body = handle_http_request(
                relay,
                method="POST",
                path=self.path,
                authorization=self.headers.get("Authorization", ""),
                content_length=content_length,
                body=self.rfile.read(body_size),
            )
            self._respond(status, body, "text/plain; charset=utf-8")

        def log_message(self, format: str, *args: object) -> None:
            return

        def _respond(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    return RelayRequestHandler


def _invalid_body_response(content_length: str | None) -> tuple[int, bytes] | None:
    try:
        body_size = int(content_length) if content_length is not None else 0
    except ValueError:
        return 400, b"invalid content length\n"
    if body_size < 1 or body_size > MAX_REQUEST_BODY_BYTES:
        return 400, b"invalid request body\n"
    return None


def run_polling(
    relay: RelayService,
    telegram_client: TelegramClient,
    allowed_chat_id: str,
    *,
    max_cycles: int | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Run outbound Telegram polling; errors remain local and never trigger remediation."""
    consecutive_failures = 0
    cycles = 0
    while True:
        retry_after = 0
        polling_failed = False
        try:
            delivered = _poll_once(relay, telegram_client, allowed_chat_id)
        except Exception as exc:
            LOGGER.warning(
                "telegram_polling_failed error_type=%s consecutive_failures=%d",
                type(exc).__name__,
                consecutive_failures + 1,
            )
            if isinstance(exc, PollRateLimit):
                retry_after = exc.seconds
            polling_failed = True
            delivered = False
        cycles += 1
        if delivered:
            relay.mark_healthy()
            consecutive_failures = 0
            delay = 1
        else:
            if not polling_failed and consecutive_failures == 0:
                LOGGER.warning("telegram_delivery_failed reason=send_message_rejected")
            if not retry_after:
                relay.mark_unhealthy()
            consecutive_failures += 1
            delay = max(retry_after, min(2 ** min(consecutive_failures - 1, 5), 30))
        if max_cycles is not None and cycles >= max_cycles:
            return
        sleep_fn(delay)


def _poll_once(relay: RelayService, telegram_client: TelegramClient, allowed_chat_id: str) -> bool:
    try:
        if not relay.deliver_daily_backup_check(telegram_client.send_message):
            LOGGER.warning("daily_backup_delivery_failed")
    except Exception as exc:
        LOGGER.warning("daily_backup_check_failed error_type=%s", type(exc).__name__)
    offset = relay.current_offset()
    for update in telegram_client.get_updates(offset):
        if relay.is_update_processed(update):
            continue
        reply = relay.handle_update(update)
        if reply is not None and not telegram_client.send_message(allowed_chat_id, reply):
            return False
        relay.acknowledge_update(update)
    if not relay.deliver_backup_report(telegram_client.send_message):
        return False
    if not relay.deliver_pvc_backup_reports(telegram_client.send_message):
        return False
    if not relay.deliver_pvc_backup_job_failures(telegram_client.send_message):
        return False
    if not relay.deliver_pvc_backup_missed_schedules(telegram_client.send_message):
        return False
    if not relay.deliver_pvc_backup_sequence_alerts(telegram_client.send_message):
        return False
    return relay.deliver_quarterly_audit_report(telegram_client.send_message)


def main() -> None:
    from http.server import ThreadingHTTPServer

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _log_notification_receipt_session_start()

    token = _read_configured_secret("TELEGRAM_BOT_TOKEN_FILE")
    allowed_chat_id = _read_configured_secret("ALLOWED_CHAT_ID_FILE")
    alertmanager_auth_token = _read_configured_secret("ALERTMANAGER_AUTH_TOKEN_FILE")
    telegram_client = TelegramClient(token)
    k8s_client = KubernetesClient()
    relay = RelayService(
        allowed_chat_id=allowed_chat_id,
        alertmanager_auth_token=alertmanager_auth_token,
        k8s_client=k8s_client,
        prometheus_client=PrometheusClient(),
        offset_store=ConfigMapOffsetStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
        ),
        alert_state_store=ConfigMapAlertStateStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
        ),
        issues_only=True,
        backup_delivery_store=ConfigMapBackupDeliveryStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
        ),
        book_backup_delivery_store=ConfigMapBackupDeliveryStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
            storage_key=CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY,
        ),
        youtube_backup_delivery_store=ConfigMapBackupDeliveryStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
            storage_key=CONFIGMAP_YOUTUBE_BACKUP_DELIVERED_RUN_IDS_KEY,
        ),
        crawler_backup_delivery_store=ConfigMapBackupDeliveryStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
            storage_key=CONFIGMAP_CRAWLER_BACKUP_DELIVERED_RUN_IDS_KEY,
        ),
        job_failure_delivery_store=ConfigMapBackupDeliveryStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
            storage_key=CONFIGMAP_PVC_JOB_FAILURE_DELIVERED_IDS_KEY,
        ),
        missed_schedule_delivery_store=ConfigMapBackupDeliveryStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
            storage_key=CONFIGMAP_PVC_MISSED_DELIVERED_IDS_KEY,
        ),
        sequence_delivery_store=ConfigMapBackupDeliveryStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
            storage_key=CONFIGMAP_PVC_SEQUENCE_DELIVERED_IDS_KEY,
        ),
        quarterly_audit_delivery_store=ConfigMapQuarterlyAuditDeliveryStore(
            k8s_client,
            namespace=RELAY_NAMESPACE,
            name=RELAY_STATE_CONFIGMAP,
        ),
        alert_callback=lambda message: telegram_client.send_message(allowed_chat_id, message),
    )
    from .weekly_report import WeeklyReport
    relay.weekly_report = WeeklyReport(
        k8s_client, relay._alert_state_lock,
        lambda message: telegram_client.send_message(allowed_chat_id, message),
    )
    threading.Thread(target=relay.weekly_report.run, daemon=True).start()
    polling_thread = threading.Thread(
        target=run_polling,
        args=(relay, telegram_client, allowed_chat_id),
        daemon=True,
    )
    polling_thread.start()
    from .public_watch import run as watch_public
    threading.Thread(target=watch_public, daemon=True, args=(
        k8s_client, RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP,
        lambda message: telegram_client.send_message(allowed_chat_id, message),
    )).start()
    port = int(os.getenv("RELAY_HTTP_PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), create_http_handler(relay)).serve_forever()


def _count_line(label: str, ready: int, total: int) -> str:
    return f"{label}: {ready}/{total}"


def _count_nodes_ready(nodes: list[dict[str, Any]]) -> int:
    return sum(_has_true_condition(node, "Ready") for node in nodes)


def _count_pods_ready(pods: list[dict[str, Any]]) -> int:
    return sum(_has_true_condition(pod, "Ready") for pod in pods)


def _has_true_condition(resource: dict[str, Any], condition_type: str) -> bool:
    status = resource.get("status")
    conditions = status.get("conditions") if isinstance(status, dict) else None
    if not isinstance(conditions, list):
        return False
    return any(
        isinstance(condition, dict)
        and condition.get("type") == condition_type
        and condition.get("status") == "True"
        for condition in conditions
    )


def _count_unavailable_deployments(deployments: list[dict[str, Any]]) -> int:
    unavailable = 0
    for deployment in deployments:
        spec = deployment.get("spec")
        status = deployment.get("status")
        desired = spec.get("replicas", 1) if isinstance(spec, dict) else 1
        available = status.get("availableReplicas", 0) if isinstance(status, dict) else 0
        if not isinstance(desired, int) or not isinstance(available, int) or available < desired:
            unavailable += 1
    return unavailable


def _count_bound_pvcs(pvcs: list[dict[str, Any]]) -> int:
    return sum(
        isinstance(pvc.get("status"), dict) and pvc["status"].get("phase") == "Bound"
        for pvc in pvcs
    )


def _read_file(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        value = handle.read().strip()
    if not value:
        raise ValueError("configured secret file is empty")
    return value


def _read_configured_secret(environment_name: str) -> str:
    path = os.getenv(environment_name)
    if not path:
        raise RuntimeError(f"{environment_name} must point to a mounted secret file")
    return _read_file(path)


def _decode_object(body: bytes) -> dict[str, Any]:
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("response must be a JSON object")
    return payload


def _read_backup_report(k8s_client: KubernetesClient) -> dict[str, str] | None:
    """Return only a complete, allow-listed backup status report from its fixed ConfigMap."""
    try:
        config_map = k8s_client.get_config_map(RELAY_NAMESPACE, BACKUP_STATUS_CONFIGMAP)
    except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
        LOGGER.warning("backup_report_ignored reason=unavailable error_type=%s", type(exc).__name__)
        return None
    data = config_map.get("data")
    if not isinstance(data, dict) or set(data) - {"retention_summary"} != BACKUP_REPORT_KEYS:
        LOGGER.warning("backup_report_ignored reason=invalid_keys")
        return None
    if not all(isinstance(data[key], str) for key in BACKUP_REPORT_KEYS):
        LOGGER.warning("backup_report_ignored reason=invalid_value_type")
        return None
    run_id = data["run_id"]
    status = data["status"]
    completed_at = data["completed_at"]
    stage = data["stage"]
    if not SAFE_BACKUP_RUN_ID.fullmatch(run_id):
        LOGGER.warning("backup_report_ignored reason=invalid_run_id")
        return None
    if status not in BACKUP_STATUS_MESSAGES:
        LOGGER.warning("backup_report_ignored reason=invalid_status")
        return None
    if not _is_utc_timestamp(completed_at):
        LOGGER.warning("backup_report_ignored reason=invalid_completed_at")
        return None
    if not SAFE_BACKUP_STAGE.fullmatch(stage):
        LOGGER.warning("backup_report_ignored reason=invalid_stage")
        return None
    if ((status in {"completed", "unchanged"} and stage != status)
            or (status in {"failed", "restore_failed"} and stage in {"completed", "unchanged"})):
        LOGGER.warning("backup_report_ignored reason=inconsistent_status_stage")
        return None
    return {"run_id": run_id, "status": status, "completed_at": completed_at, "stage": stage}


def _log_notification_receipt_session_start() -> None:
    """Mark the start of retained receipt logs without affecting relay startup."""
    try:
        marker = {"schema_version": 1, "started_at": datetime.now(timezone.utc).isoformat()}
        LOGGER.info("notification_receipt_session_start %s", json.dumps(
            marker, sort_keys=True, separators=(",", ":")
        ))
    except Exception:
        # Receipt observability must not prevent startup or delivery.
        pass


def _log_notification_delivery_receipt(kind: str, report: dict[str, str], message: str) -> None:
    """Record API acceptance hashes without affecting delivery or exposing payloads."""
    try:
        receipt = {
            "schema_version": 1,
            "kind": kind,
            "run_id": report["run_id"],
            "report_sha256": hashlib.sha256(json.dumps(
                report, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")).hexdigest(),
            "message_sha256": hashlib.sha256(message.encode("utf-8")).hexdigest(),
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }
        LOGGER.info("notification_delivery_receipt %s", json.dumps(
            receipt, sort_keys=True, separators=(",", ":")
        ))
    except Exception:
        # Logging must not turn an accepted send into a retry or skip dedupe persistence.
        pass


def _format_backup_report_message(report: dict[str, str]) -> str:
    """Describe only the outcome established at the validated backup completion time."""
    status, stage = report["status"], report["stage"]
    message = BACKUP_STATUS_MESSAGES[status]
    if status in {"completed", "unchanged"}:
        return (message + "\nPortal: 백업을 위한 계획 정지 후 가용 상태 복귀 확인"
                "\n복귀 확인은 백업 완료 시각 기준입니다.")
    if status == "failed" and stage in {"retention", "retention-cleanup"}:
        message = "[백업 정리 실패]\n대상: Portal 데이터\n상태: 새 백업·복원 검증은 성공했으나 오래된 백업 정리에 실패했습니다."
    elif stage in PORTAL_RETURN_FAILURE_STAGES:
        message = "[Portal 복귀 확인 실패]\n상태: 백업 후 Portal 가용 상태 복귀 확인에 실패했습니다.\n대상: Portal"
    return message + "\n구분: 계획 정지 정상 종료 확인 전 또는 서비스 상태 별도 확인 필요"


DAILY_TARGETS = {
    "portal": "Portal", "book": "책 메모", "youtube": "유튜브 메모",
    "crawler": "뉴스", "car": "차량", "trade": "거래", "homeops": "HomeOps",
}


def _tail_results(raw, now, today):
    # Only consume fixed, recent observations. Never forward journal text.
    try:
        if not isinstance(raw, str) or len(raw) > 512:
            raise ValueError
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {"day", "observed_at", "trade", "homeops"}:
            raise ValueError
        if not UTC_ISO8601_TIMESTAMP.fullmatch(value["observed_at"]):
            raise ValueError
        observed = datetime.fromisoformat(value["observed_at"].replace("Z", "+00:00"))
        if (value["day"] != today or observed.astimezone(PVC_BACKUP_TIME_ZONE).date().isoformat() != today
                or not timedelta(0) <= now - observed <= timedelta(minutes=15)):
            raise ValueError
        return {k: value[k] if value[k] in ("verified", "missing") else "unknown"
                for k in ("trade", "homeops")}
    except (ValueError, TypeError, OverflowError):
        return {"trade": "unknown", "homeops": "unknown"}


def _daily_results(client, now, today, tail):
    results = dict.fromkeys(DAILY_TARGETS, "unknown")
    try:
        state = _read_pvc_backup_sequence_state(client)
        if state and state["deactivated_at"] is None and state["active_from"] and state["active_from"].isoformat() <= today:
            day = state["run_date"]
            if day is None or day < today:
                results.update(dict.fromkeys(PVC_BACKUP_SEQUENCE_SERVICES, "missing"))
            elif (day == today and state["updated_at"] <= now
                  and state["updated_at"].astimezone(PVC_BACKUP_TIME_ZONE).date().isoformat() == today):
                for service in PVC_BACKUP_SEQUENCE_SERVICES:
                    result = state["results"].get(service)
                    results[service] = "verified" if result in ("passed", "retention_failed") else "missing"
    except (OSError, URLError, ValueError, TypeError, OverflowError, KeyError, AttributeError):
        pass
    car = car_backup_summary(client, now, require_today=True)
    if car["verified"]:
        results["car"] = "verified"
    elif car.get('last_attempt_status') != 'uncertain' and car["status_reason"] in ("backup_missed", "backup_expired"):
        results["car"] = "missing"
    results.update(_tail_results(tail, now, today))
    return results


def _daily_message(today, results, previous):
    lines = []
    for status, label in (("missing", "완료 기록 없음"), ("unknown", "확인 불가")):
        names = [name for key, name in DAILY_TARGETS.items() if results[key] == status]
        if names:
            lines.append(label + ": " + ", ".join(names))
    restored = [name for key, name in DAILY_TARGETS.items()
                if results[key] == "verified" and previous.get(key) in ("missing", "unknown")]
    if restored:
        lines.append("완료 확인: " + ", ".join(restored))
    heading = "[백업 7종 점검]" if any(v != "verified" for v in results.values()) else "[백업 7종 정상 확인]"
    return "\n".join([heading, f"기준: {today} 09:00 KST 이후", *lines])


def _read_pvc_backup_sequence_state(k8s_client: KubernetesClient) -> dict[str, Any] | None:
    """Read only the fixed host sequence state with a strict, secret-free schema."""
    try:
        config_map = k8s_client.get_config_map(BOOK_BACKUP_NAMESPACE, PVC_BACKUP_SEQUENCE_CONFIGMAP)
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if not isinstance(config_map, dict):
        raise ValueError("invalid backup sequence ConfigMap")
    metadata = config_map.get("metadata")
    if (not isinstance(metadata, dict)
            or metadata.get("name") != PVC_BACKUP_SEQUENCE_CONFIGMAP
            or metadata.get("namespace") != BOOK_BACKUP_NAMESPACE):
        raise ValueError("invalid backup sequence ConfigMap")
    data = config_map.get("data", {})
    if isinstance(data, dict) and set(data) <= {"active_from", "deactivated_at"}:
        if "active_from" in data and "deactivated_at" in data:
            raise ValueError("conflicting backup sequence activation state")
        deactivated_at = _parse_sequence_deactivated_at(data)
        raw_active_from = data.get("active_from")
        if "active_from" not in data:
            return {"active_from": None, "run_date": None, "deactivated_at": deactivated_at}
        if not isinstance(raw_active_from, str):
            raise ValueError("invalid backup sequence activation date")
        try:
            active_from = date.fromisoformat(raw_active_from)
        except ValueError as exc:
            raise ValueError("invalid backup sequence activation date") from exc
        if raw_active_from != active_from.isoformat():
            raise ValueError("invalid backup sequence activation date")
        return {"active_from": active_from, "run_date": None, "deactivated_at": None}
    if (not isinstance(data, dict) or not PVC_BACKUP_SEQUENCE_KEYS <= set(data)
            or set(data) - PVC_BACKUP_SEQUENCE_KEYS - {"active_from", "deactivated_at", "portal_evidence_refresh"}
            or ("active_from" in data and "deactivated_at" in data)):
        raise ValueError("invalid backup sequence state schema")
    if not all(isinstance(value, str) for value in data.values()):
        raise ValueError("invalid backup sequence state fields")
    if ("portal_evidence_refresh" in data
            and data["portal_evidence_refresh"] not in {"passed", "failed"}):
        raise ValueError("invalid backup sequence evidence refresh result")
    if not UTC_ISO8601_TIMESTAMP.fullmatch(data["updated_at"]):
        raise ValueError("invalid backup sequence update time")
    try:
        run_date = date.fromisoformat(data["run_date"])
        active_from = date.fromisoformat(data["active_from"]) if "active_from" in data else None
        deactivated_at = _parse_sequence_deactivated_at(data)
        updated_at = datetime.fromisoformat(data["updated_at"].replace("Z", "+00:00"))
        results = json.loads(data["results"])
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid backup sequence state fields") from exc
    if (data["run_date"] != run_date.isoformat()
            or (active_from is not None and data["active_from"] != active_from.isoformat())
            or data["status"] not in {"running", "completed", "blocked"}
            or data["current"] not in (*PVC_BACKUP_SEQUENCE_SERVICES, "none")
            or updated_at.tzinfo is None or updated_at.utcoffset() != timedelta(0)
            or not isinstance(results, dict)
            or any(key not in PVC_BACKUP_SEQUENCE_SERVICES
                   or value not in {"passed", "retention_failed", "runner_failed", "failed_before_runner", "skipped"}
                   for key, value in results.items())):
        raise ValueError("invalid backup sequence state fields")
    return {"run_date": data["run_date"], "status": data["status"],
            "current": data["current"], "updated_at": updated_at, "results": results,
            "active_from": active_from, "deactivated_at": deactivated_at}


def _parse_sequence_deactivated_at(data: dict[str, Any]) -> datetime | None:
    if "deactivated_at" not in data:
        return None
    raw = data["deactivated_at"]
    if not isinstance(raw, str) or not UTC_ISO8601_TIMESTAMP.fullmatch(raw):
        raise ValueError("invalid backup sequence deactivation time")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid backup sequence deactivation time") from exc
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("invalid backup sequence deactivation time")
    return parsed


def _read_pvc_backup_sequence_active_from(k8s_client: KubernetesClient) -> date | None:
    """Read activation history from the relay-owned persistent state."""
    config_map = k8s_client.get_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP)
    data = config_map.get("data") if isinstance(config_map, dict) else None
    if not isinstance(data, dict):
        raise ValueError("invalid relay sequence activation state")
    raw = data.get(CONFIGMAP_PVC_SEQUENCE_ACTIVE_FROM_KEY)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("invalid relay sequence activation date")
    try:
        active_from = date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError("invalid relay sequence activation date") from exc
    if raw != active_from.isoformat():
        raise ValueError("invalid relay sequence activation date")
    return active_from


def _backup_monitor_active_from(k8s_client: KubernetesClient, now: datetime) -> date:
    """Start monitoring on the next local day, without judging pre-install schedules."""
    config_map = k8s_client.get_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP)
    data = config_map.get("data") if isinstance(config_map, dict) else None
    if not isinstance(data, dict):
        raise ValueError("invalid backup monitor state")
    raw = data.get(PVC_BACKUP_MONITOR_ACTIVE_FROM_KEY)
    if raw is None:
        active_from = now.astimezone(PVC_BACKUP_TIME_ZONE).date() + timedelta(days=1)
        k8s_client.patch_config_map(RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP,
                                    {PVC_BACKUP_MONITOR_ACTIVE_FROM_KEY: active_from.isoformat()})
        return active_from
    if not isinstance(raw, str):
        raise ValueError("invalid backup monitor start date")
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError("invalid backup monitor start date") from exc


def _read_pvc_backup_missed_schedules(
    k8s_client: KubernetesClient, now: datetime, active_from: date
) -> list[tuple[str, str]]:
    """Find active daily schedules missed today or yesterday after their grace period."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("backup schedule check requires timezone-aware time")
    local_now = now.astimezone(PVC_BACKUP_TIME_ZONE)
    missed = []
    for service, cronjob_name in PVC_BACKUP_CRONJOBS.items():
        schedule, hour, minute = PVC_BACKUP_DAILY_SCHEDULES[service]
        today_due = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        due_dates = (today_due - timedelta(days=1), today_due)
        due_dates = [due for due in due_dates
                     if due.date() >= active_from and local_now >= due + PVC_BACKUP_MISSED_GRACE]
        if not due_dates:
            continue
        try:
            cronjob = k8s_client.get_cron_job(BOOK_BACKUP_NAMESPACE, cronjob_name)
        except HTTPError as exc:
            if exc.code == 404:
                raise ValueError("fixed backup CronJob is unavailable") from exc
            raise
        if not isinstance(cronjob, dict):
            raise ValueError("invalid fixed backup CronJob schedule")
        metadata = cronjob.get("metadata")
        spec = cronjob.get("spec")
        status = cronjob.get("status")
        if (
            cronjob.get("apiVersion") != "batch/v1" or cronjob.get("kind") != "CronJob"
            or not isinstance(metadata, dict) or metadata.get("name") != cronjob_name
            or metadata.get("namespace") != BOOK_BACKUP_NAMESPACE
            or not isinstance(metadata.get("uid"), str) or not SAFE_K8S_UID.fullmatch(metadata["uid"])
            or not isinstance(spec, dict) or spec.get("schedule") != schedule
            or spec.get("timeZone") != "Asia/Seoul"
            or not isinstance(spec.get("suspend"), bool)
            or spec.get("startingDeadlineSeconds") != 300
            or not isinstance(status, dict)
        ):
            raise ValueError("invalid fixed backup CronJob schedule")
        if spec["suspend"]:
            continue
        last_schedule = status.get("lastScheduleTime")
        if last_schedule is None:
            missed.extend((service, due.date().isoformat()) for due in due_dates)
            continue
        if not isinstance(last_schedule, str):
            raise ValueError("invalid backup CronJob last schedule time")
        try:
            parsed = datetime.fromisoformat(last_schedule.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("invalid backup CronJob last schedule time") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None or parsed > now + timedelta(minutes=5):
            raise ValueError("invalid backup CronJob last schedule time")
        missed.extend((service, due.date().isoformat()) for due in due_dates
                      if parsed < due.astimezone(timezone.utc))
    return missed


def _read_pvc_backup_job_failures(k8s_client: KubernetesClient) -> list[tuple[str, str, str]]:
    """Read terminal failed Jobs only when their CronJob ownership is current."""
    owners: dict[tuple[str, str], str] = {}
    for service, cronjob_name in PVC_BACKUP_CRONJOBS.items():
        try:
            cronjob = k8s_client.get_cron_job(BOOK_BACKUP_NAMESPACE, cronjob_name)
        except HTTPError as exc:
            if exc.code == 404:  # A not-yet-installed backup CronJob is optional.
                continue
            raise
        if not isinstance(cronjob, dict):
            raise ValueError("invalid fixed backup CronJob response")
        metadata = cronjob.get("metadata")
        if (cronjob.get("apiVersion") != "batch/v1" or cronjob.get("kind") != "CronJob"
                or not isinstance(metadata, dict) or metadata.get("name") != cronjob_name
                or metadata.get("namespace") != BOOK_BACKUP_NAMESPACE
                or not isinstance(metadata.get("uid"), str)
                or not SAFE_K8S_UID.fullmatch(metadata["uid"])):
            raise ValueError("invalid fixed backup CronJob response")
        owners[(cronjob_name, metadata["uid"])] = service
    if not owners:
        return []

    failures: list[tuple[str, str, str]] = []
    for job in k8s_client.list_jobs(BOOK_BACKUP_NAMESPACE):
        if (not isinstance(job, dict)
                or job.get("apiVersion") not in (None, "batch/v1")
                or job.get("kind") not in (None, "Job")):
            continue
        metadata = job.get("metadata")
        status = job.get("status")
        if (not isinstance(metadata, dict) or metadata.get("namespace") != BOOK_BACKUP_NAMESPACE
                or not isinstance(metadata.get("uid"), str)
                or not SAFE_K8S_UID.fullmatch(metadata["uid"])
                or not isinstance(status, dict) or not isinstance(status.get("conditions"), list)):
            continue
        annotations = metadata.get("annotations")
        if (not isinstance(annotations, dict)
                or annotations.get("cronjob.kubernetes.io/instantiate") == "manual"):
            continue
        scheduled_at = annotations.get("batch.kubernetes.io/cronjob-scheduled-timestamp")
        if not isinstance(scheduled_at, str):
            continue
        try:
            scheduled_time = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
        except ValueError:
            continue
        if scheduled_time.tzinfo is None or scheduled_time.utcoffset() is None:
            continue
        conditions = status["conditions"]
        if not all(isinstance(condition, dict) for condition in conditions):
            continue
        if (not any(c.get("type") == "Failed" and c.get("status") == "True" for c in conditions)
                or any(c.get("type") == "Complete" and c.get("status") == "True" for c in conditions)):
            continue
        references = metadata.get("ownerReferences")
        if not isinstance(references, list):
            continue
        controllers = [reference for reference in references
                       if isinstance(reference, dict) and reference.get("controller") is True]
        if len(controllers) != 1:
            continue
        owner = controllers[0]
        if owner.get("apiVersion") != "batch/v1" or owner.get("kind") != "CronJob":
            continue
        if not isinstance(owner.get("name"), str) or not isinstance(metadata.get("name"), str):
            continue
        if not metadata["name"].startswith(owner["name"] + "-"):
            continue
        service = owners.get((owner.get("name"), owner.get("uid")))
        if service is not None:
            failures.append((service, metadata["uid"],
                             scheduled_time.astimezone(PVC_BACKUP_TIME_ZONE).strftime("%Y-%m-%d %H:%M")))
    return failures


def _read_pvc_backup_report(k8s_client: KubernetesClient, service: str, *,
                            include_completed_at: bool = False) -> dict[str, str] | None:
    """Accept only fixed PVC backup state; never return its raw evidence."""
    if service not in PVC_BACKUP_SERVICES:
        raise ValueError("PVC backup service is not allow-listed")
    spec = PVC_BACKUP_SERVICES[service]
    try:
        config_map = k8s_client.get_config_map(BOOK_BACKUP_NAMESPACE, spec.configmap)
    except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
        warning_key = (service, type(exc).__name__, getattr(exc, "code", None))
        now = time.monotonic()
        last_warning = _PVC_BACKUP_WARNING_AT.get(warning_key)
        if last_warning is None or now - last_warning >= PVC_BACKUP_WARNING_INTERVAL_SECONDS:
            LOGGER.warning("pvc_backup_report_ignored service=%s reason=unavailable error_type=%s", service, type(exc).__name__)
            _PVC_BACKUP_WARNING_AT[warning_key] = now
        return None
    for warning_key in tuple(_PVC_BACKUP_WARNING_AT):
        if warning_key[0] == service:
            del _PVC_BACKUP_WARNING_AT[warning_key]
    data = config_map.get("data")
    if (not isinstance(data, dict) or not PVC_BACKUP_REPORT_KEYS <= set(data)
            or set(data) - PVC_BACKUP_REPORT_KEYS - {"retention_status", "retention_completed_at", "retention_summary"}
            or not all(isinstance(value, str) for value in data.values())):
        LOGGER.warning("pvc_backup_report_ignored service=%s reason=invalid_schema", service)
        return None
    run_id, status, completed_at, stage = (data[key] for key in ("run_id", "status", "completed_at", "stage"))
    if status not in {"running", "failed", "completed"}:
        return None  # Empty bootstrap and unknown states are not reports.
    if (not SAFE_BOOK_BACKUP_RUN_ID.fullmatch(run_id) or not _is_utc_timestamp(completed_at)
            or not SAFE_BACKUP_STAGE.fullmatch(stage)):
        LOGGER.warning("pvc_backup_report_ignored service=%s reason=invalid_fields", service)
        return None
    if status == "running":
        if data["evidence"] != "" or data["lock_run_id"] != run_id:
            LOGGER.warning("pvc_backup_report_ignored service=%s reason=inconsistent_state", service)
            return None
        started_at = datetime.strptime(completed_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - started_at < PVC_BACKUP_STALE_AFTER:
            return None
        return {"run_id": run_id, "status": "stalled"}
    if status == "failed":
        valid_state = data["evidence"] == "" and data["lock_run_id"] in {"", run_id}
    else:
        evidence_lines = set(data["evidence"].splitlines())
        valid_state = (
            data["lock_run_id"] == "" and stage == "completed"
            and {"schema_version=1", f"scope={spec.scope}", "backup_status=success", "restore_status=success"}
            <= evidence_lines
        )
    if not valid_state:
        LOGGER.warning("pvc_backup_report_ignored service=%s reason=inconsistent_state", service)
        return None
    report = {"run_id": run_id, "status": status}
    if include_completed_at:
        report["completed_at"] = completed_at
    return report


def _read_quarterly_audit_report(k8s_client: KubernetesClient) -> dict[str, str] | None:
    """Return only a complete, allow-listed quarterly audit report from its fixed ConfigMap."""
    try:
        config_map = k8s_client.get_config_map(RELAY_NAMESPACE, QUARTERLY_AUDIT_STATUS_CONFIGMAP)
    except (OSError, URLError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        LOGGER.warning("quarterly_audit_report_ignored reason=unavailable error_type=%s", type(exc).__name__)
        return None
    data = config_map.get("data") if isinstance(config_map, dict) else None
    if not isinstance(data, dict) or frozenset(data) not in {
        QUARTERLY_AUDIT_REPORT_KEYS, QUARTERLY_AUDIT_REPORT_KEYS | SLO_SUMMARY_KEYS,
        QUARTERLY_AUDIT_REPORT_KEYS | SLO_SUMMARY_KEYS | {"slo_evidence_reason"},
        QUARTERLY_AUDIT_REPORT_KEYS | SLO_SUMMARY_KEYS | {"slo_evidence_reason", "slo_criteria"},
    }:
        LOGGER.warning("quarterly_audit_report_ignored reason=invalid_keys")
        return None
    if not all(isinstance(value, str) for value in data.values()):
        LOGGER.warning("quarterly_audit_report_ignored reason=invalid_value_type")
        return None
    if not SAFE_QUARTERLY_AUDIT_RUN_ID.fullmatch(data["run_id"]):
        LOGGER.warning("quarterly_audit_report_ignored reason=invalid_run_id")
        return None
    if data["status"] not in {"passed", "failed"}:
        LOGGER.warning("quarterly_audit_report_ignored reason=invalid_status")
        return None
    if not _is_utc_timestamp(data["completed_at"]):
        LOGGER.warning("quarterly_audit_report_ignored reason=invalid_completed_at")
        return None
    if any(data[key] not in {"passed", "failed"} for key in ("health_audit", "backup_check", "recovery_lab")):
        LOGGER.warning("quarterly_audit_report_ignored reason=invalid_check_status")
        return None
    all_checks_passed = all(
        data[key] == "passed" for key in ("health_audit", "backup_check", "recovery_lab")
    )
    if (data["status"] == "passed") != all_checks_passed:
        LOGGER.warning("quarterly_audit_report_ignored reason=inconsistent_status")
        return None
    if "slo_evidence" in data:
        count_keys = ("slo_days_recorded", "slo_days_ok", "slo_days_unobservable")
        reason = data.get("slo_evidence_reason", "none")
        criteria = data.get("slo_criteria")
        if criteria is not None and criteria not in {"unknown", "empty", "legacy_900", "freshness_1800", "mixed"}:
            LOGGER.warning("quarterly_audit_report_ignored reason=invalid_slo_criteria")
            return None
        if reason in {"not_collected", "read_failed", "invalid_records"}:
            if (data["slo_evidence"] != "unobservable" or any(data[key] != "unknown" for key in count_keys)
                    or criteria not in (None, "unknown")):
                LOGGER.warning("quarterly_audit_report_ignored reason=inconsistent_slo_unavailable")
                return None
            return data
        if reason != "none":
            LOGGER.warning("quarterly_audit_report_ignored reason=invalid_slo_reason")
            return None
        if any(re.fullmatch(r"(?:[0-9]|[12][0-9]|30)", data[key]) is None for key in count_keys):
            LOGGER.warning("quarterly_audit_report_ignored reason=invalid_slo_counts")
            return None
        recorded, ok, unknown = (int(data[key]) for key in count_keys)
        if (criteria == "unknown" or (criteria == "empty" and recorded != 0)
                or (criteria in {"legacy_900", "freshness_1800", "mixed"} and recorded == 0)
                or (criteria == "mixed" and data["slo_evidence"] != "unobservable")):
            LOGGER.warning("quarterly_audit_report_ignored reason=inconsistent_slo_criteria")
            return None
        expected_result = "unobservable" if recorded < 30 or unknown or criteria == "mixed" else "passed" if ok == 30 else "failed"
        # Counts cannot establish date coverage; the producer may mark healthy records unobservable.
        if ok + unknown > recorded or data["slo_evidence"] not in {expected_result, "unobservable"}:
            LOGGER.warning("quarterly_audit_report_ignored reason=inconsistent_slo_summary")
            return None
    return data


def _format_quarterly_audit_message(report: dict[str, str]) -> str:
    """Format the allow-listed audit result without identifiers or command output."""
    result = "완료" if report["status"] == "passed" else "실패"
    health = "통과" if report["health_audit"] == "passed" else "실패"
    backup = "통과" if report["backup_check"] == "passed" else "실패"
    recovery = "통과" if report["recovery_lab"] == "passed" else "실패"
    action = "조치: 실패 항목이 있으면 운영 문서에 따라 확인 필요" if report["status"] == "failed" else "조치: 추가 조치 없음"
    slo_lines = []
    if "slo_evidence" in report:
        reason = report.get("slo_evidence_reason", "none")
        if reason != "none":
            reason_text = {"not_collected": "집계 미실행", "read_failed": "증적 읽기 실패", "invalid_records": "증적 형식 검증 실패"}[reason]
            slo_lines = [f"SLO 평가: 판단 보류 ({reason_text})", "일일 기록·전체 상태 조건 충족·데이터 미관측 일수: 확인 불가"]
        else:
            if report["slo_evidence"] == "unobservable":
                pending_reasons = []
                if report.get("slo_criteria") == "mixed":
                    pending_reasons.append("동일 기준 30일 미충족")
                if int(report["slo_days_recorded"]) < 30:
                    pending_reasons.append("일일 기록 30일 미충족")
                if int(report["slo_days_unobservable"]) > 0:
                    pending_reasons.append("데이터 미관측 포함")
                if not pending_reasons:
                    pending_reasons.append("평가 기간 검증 미충족")
                slo_result = f"판단 보류 ({', '.join(pending_reasons)})"
            else:
                slo_result = {"passed": "통과", "failed": "기준 미충족"}[report["slo_evidence"]]
            slo_lines = [
                f"SLO 평가: {slo_result}",
                f"일일 기록 {report['slo_days_recorded']}/30일, 전체 상태 조건 충족 {report['slo_days_ok']}일, "
                f"데이터 미관측 {report['slo_days_unobservable']}일",
            ]
        if report.get("slo_criteria") in {"legacy_900", "freshness_1800", "mixed"}:
            criteria_label = {"legacy_900": "신선도 15분", "freshness_1800": "신선도 30분", "mixed": "신선도 15분·30분 혼합, 동일 기준 30일 아님"}[report["slo_criteria"]]
            slo_lines.append(f"판정 기준: {criteria_label}")
        slo_lines.extend([
            "SLO는 과거 관측이며 계획된 백업 정지가 포함될 수 있습니다.",
            "현재 상태 점검과 별도입니다.",
        ])
        if report["status"] == "passed" and report["slo_evidence"] != "passed":
            action = "조치: SLO 기준 미충족 원인 확인 필요" if report["slo_evidence"] == "failed" else "조치: SLO 판단 보류 사유 확인 필요"
    return "\n".join(
        [
            f"[월간 SRE 점검 {result}]",
            f"상태 점검: {health}",
            f"백업 검증 상태: {backup}",
            f"격리 Pod 복구 훈련: {recovery}",
            *slo_lines,
            action,
        ]
    )


def _is_utc_timestamp(value: str) -> bool:
    if not CANONICAL_UTC_TIMESTAMP.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def _alert_state_key(fingerprint: str) -> str:
    return hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()



CAR_BACKUP_STATE = "car-care-backup-state"
CAR_BACKUP_SCOPE = "car-care-db-only"


RETENTION_REASONS = frozenset({"none", "unknown", "cleanup_failed", "evidence_expired", "inventory_changed",
    "listing_failed", "deletion_failed", "deletion_unconfirmed", "evidence_mismatch", "inventory_invalid",
    "protected_restore_failed", "candidate_verification_failed"})


def retention_summary_for_display(raw, now):
    """Validate independent cleanup evidence and expose only bounded public fields."""
    try:
        if not isinstance(raw, str) or not 0 < len(raw.encode()) <= 2048:
            return {}
        def unique(pairs):
            value = dict(pairs)
            if len(value) != len(pairs):
                raise ValueError("duplicate cleanup key")
            return value
        value = json.loads(raw, object_pairs_hook=unique)
        keys = {"schema_version", "status", "finished_at", "kept_count", "deleted_count", "reclaimed_bytes"}
        if (not isinstance(value, dict) or set(value) - {"reason"} != keys
                or type(value["schema_version"]) is not int or value["schema_version"] != 1
                or value["status"] not in {"success", "failure"}
                or not _is_utc_timestamp(value["finished_at"])):
            return {}
        finished = datetime.strptime(value["finished_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if finished > now:
            return {}
        reason = value.get("reason", "unknown")
        if not isinstance(reason, str) or reason not in RETENTION_REASONS:
            return {}
        if "reason" in value and ((value["status"] == "success" and reason != "none")
                                  or (value["status"] == "failure" and reason == "none")):
            return {}
        counts = ("kept_count", "deleted_count", "reclaimed_bytes")
        for key in counts:
            count = value[key]
            limit = 2**53-1 if key == "reclaimed_bytes" else 10000
            if count is None and value["status"] == "failure":
                continue
            if type(count) is not int or not 0 <= count <= limit:
                return {}
        return {"retention_status": value["status"], "retention_completed_at": value["finished_at"],
                "retention_reason": reason,
                **{"retention_"+key: value[key] for key in counts}}
    except (ValueError, TypeError, OverflowError):
        return {}


def car_backup_summary(k8s_client, now, *, require_today=False):
    """Read bounded host evidence without publishing identifiers or credentials."""
    row = dict(scope=CAR_BACKUP_SCOPE, verified=False, status_reason='backup_unverified')

    def timestamp(value):
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError('invalid car timestamp')
        parsed = datetime.fromisoformat(value.replace('Z','+00:00'))
        if parsed.tzinfo is None or parsed > now:
            raise ValueError('invalid car timestamp')
        return parsed.astimezone(timezone.utc)

    try:
        document = k8s_client.get_config_map(BOOK_BACKUP_NAMESPACE, CAR_BACKUP_STATE)
        metadata = document.get('metadata', {})
        if metadata.get('name') != CAR_BACKUP_STATE or metadata.get('namespace') != BOOK_BACKUP_NAMESPACE:
            raise ValueError('wrong car state')
        raw = document.get('data', {}).get('status_json')
        if not isinstance(raw, str) or not 0 < len(raw.encode()) <= 16384:
            raise ValueError('invalid car state size')
        def unique_object(pairs):
            value = dict(pairs)
            if len(value) != len(pairs):
                raise ValueError('duplicate car state field')
            return value
        data = json.loads(raw, object_pairs_hook=unique_object)
        if (not isinstance(data, dict) or set(data) != {'schema_version','scope','observed_at','last_attempt','proof','retention'}
                or type(data['schema_version']) is not int or data['schema_version'] != 1
                or data['scope'] != CAR_BACKUP_SCOPE):
            raise ValueError('invalid car state contract')
        observed = timestamp(data['observed_at'])
        if now-observed > timedelta(minutes=10):
            raise ValueError('stale car observer')
        attempt = data['last_attempt']
        attempt_ok = False
        if attempt is not None:
            if (not isinstance(attempt, dict) or set(attempt) != {'day','status','finished_at'}
                    or attempt['status'] not in {'success','skipped_unchanged','retention_failed','failure','uncertain'}):
                raise ValueError('invalid car attempt')
            day = datetime.strptime(attempt['day'], '%Y-%m-%d').date()
            local = now.astimezone(PVC_BACKUP_TIME_ZONE)
            if day > local.date():
                raise ValueError('future car attempt')
            finished = timestamp(attempt['finished_at']) if attempt['finished_at'] is not None else None
            if finished is not None:
                if finished > observed or finished.astimezone(PVC_BACKUP_TIME_ZONE).date() < day:
                    raise ValueError('invalid car completion')
                row.update(last_attempt_at=finished.isoformat(), last_attempt_status=attempt['status'])
                attempt_ok = (attempt['status'] in {'success','skipped_unchanged','retention_failed'}
                              and observed-finished <= timedelta(hours=36)
                              and (day == local.date() or (not require_today and local.hour < 9)))
            else:
                row['last_attempt_status'] = attempt['status']
        retention = data['retention']
        if retention is not None:
            if (not isinstance(retention, dict) or set(retention) - {'reclaimed_bytes', 'reason'} != {'status','finished_at','deleted_count','kept_count'}
                    or retention['status'] not in {'success','no_op','failure','uncertain','not_run'}
                    or any(not (retention[k] is None and retention['status'] == 'failure')
                           and (type(retention[k]) is not int or not 0 <= retention[k] <= 10000)
                           for k in ['deleted_count','kept_count'])):
                raise ValueError('invalid car retention')
            if timestamp(retention['finished_at']) > observed:
                raise ValueError('future car retention')
            reason = retention.get('reason', 'unknown')
            if not isinstance(reason, str) or reason not in RETENTION_REASONS:
                raise ValueError('invalid car cleanup reason')
            if 'reason' in retention and ((retention['status'] in {'success','no_op'} and reason != 'none')
                                          or (retention['status'] == 'failure' and reason == 'none')):
                raise ValueError('inconsistent car cleanup reason')
            reclaimed = retention.get('reclaimed_bytes')
            if reclaimed is not None and (type(reclaimed) is not int or not 0 <= reclaimed <= 2**53-1):
                raise ValueError('invalid car reclaimed bytes')
            row.update(retention_status=retention['status'], retention_deleted_count=retention['deleted_count'],
                       retention_kept_count=None if retention['status'] == 'failure' else retention['kept_count'],
                       retention_reclaimed_bytes=reclaimed,
                       retention_completed_at=retention['finished_at'], retention_reason=reason)
        proof = data['proof']
        if proof is None:
            if attempt is None or attempt['status'] == 'failure':
                row['status_reason'] = 'backup_missed'
            return row
        keys = {'backup_id','artifact_sha256','content_sha256','snapshot_sha256','finished_at',
                'restore_verified_at','restore_verified','remote_upload_status','status'}
        if (not isinstance(proof, dict) or set(proof) != keys or proof['restore_verified'] is not True
                or proof['remote_upload_status'] != 'confirmed' or proof['status'] != 'success'
                or not isinstance(proof['backup_id'],str)
                or not re.fullmatch(r'car-care-[0-9]{8}T[0-9]{6}Z-[a-f0-9]{16}',proof['backup_id'])
                or any(not isinstance(proof[k],str) or not re.fullmatch('[a-f0-9]{64}',proof[k])
                       for k in ['artifact_sha256','content_sha256','snapshot_sha256'])):
            raise ValueError('invalid car restore proof')
        created = datetime.strptime(proof['backup_id'][9:25], '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
        restored = timestamp(proof['restore_verified_at'])
        completed = timestamp(proof['finished_at'])
        if not created <= restored <= completed <= observed:
            raise ValueError('invalid car proof chronology')
        expires = restored+timedelta(days=8)
        row.update(backup_completed_at=completed.isoformat(), restore_verified_at=restored.isoformat(),
                   evidence_expires_at=expires.isoformat())
        row.update(verified=attempt_ok and expires>now,
                   status_reason='backup_verified' if attempt_ok and expires>now else
                   'backup_expired' if expires<=now else 'backup_missed')
    except (OSError, URLError, ValueError, TypeError, KeyError, OverflowError, AttributeError):
        row['verified'] = False
        row['status_reason'] = 'backup_unverified'
    return row


def service_backup_summaries(k8s_client, now=None):
    """Read fixed state objects and publish only display-safe proof fields.

    This does not create backups, refresh evidence expiry or grant the Portal
    Kubernetes credentials. Each service is independently fail-closed.
    """
    now = now or datetime.now(timezone.utc)
    result = {}
    for service, spec in PVC_BACKUP_SERVICES.items():
        row = {'scope': spec.scope, 'verified': False, 'status_reason': 'backup_unverified'}
        try:
            doc = k8s_client.get_config_map(BOOK_BACKUP_NAMESPACE, spec.configmap)
            data = doc.get('data', {})
            if isinstance(data, dict):
                row.update(retention_summary_for_display(data.get('retention_summary'), now))
            if not isinstance(data, dict) or data.get('status') != 'completed' or data.get('stage') != 'completed' or data.get('lock_run_id') != '':
                result[service] = row
                continue
            raw = data.get('evidence')
            if not isinstance(raw, str) or not 0 < len(raw.encode()) <= 16384:
                raise ValueError('invalid evidence')
            values = {}
            allowed = {'schema_version','scope','backup_status','encrypted','restore_status','backup_completed_at','restore_verified_at','evidence_expires_at','backup_id','artifact_digest','source_digest','source_runtime','restore_check','restore_path_check'}
            for line in raw.splitlines():
                if not line: continue  # Producers terminate evidence with a newline.
                key, separator, value = line.partition('=')
                if not separator or key not in allowed or key in values or not value or value != value.strip():
                    raise ValueError('invalid evidence')
                values[key] = value
            run_id = data.get('run_id', '')
            if not isinstance(run_id, str) or not SAFE_BOOK_BACKUP_RUN_ID.fullmatch(run_id):raise ValueError('invalid run')
            expected = {'backup_id':service+'-'+run_id,'schema_version':'1','scope':spec.scope,'backup_status':'success','encrypted':'true','restore_status':'success','source_runtime':'k3s-pvc','restore_path_check':'success','restore_check':('json_schema_and_optional_sqlite_quick_check' if service=='crawler' else 'sqlite_quick_check')}
            if any(values.get(k) != v for k,v in expected.items()):raise ValueError('invalid proof')
            if any(not re.fullmatch(r'sha256:[0-9a-f]{64}',values.get(k,'')) for k in ['artifact_digest','source_digest']):raise ValueError('missing digest')
            times = [datetime.strptime(values[k],'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc) for k in ['backup_completed_at','restore_verified_at','evidence_expires_at']]
            completed = datetime.strptime(data['completed_at'],'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
            if not times[0] <= times[1] <= completed <= now or times[2] <= times[1] or times[2] - times[1] > timedelta(days=1):raise ValueError('invalid chronology')
            row.update({k:values[k] for k in ['backup_completed_at','restore_verified_at','evidence_expires_at']})
            row.update(verified=times[2]>now, status_reason='backup_verified' if times[2]>now else 'backup_expired')
        except (OSError, URLError, ValueError, TypeError, KeyError, OverflowError):
            pass  # One broken service must not hide the other services.
        result[service] = row
    portal = {'scope': 'portal'}
    try:
        document = k8s_client.get_config_map(RELAY_NAMESPACE, BACKUP_STATUS_CONFIGMAP)
        data = document.get('data', {})
        if isinstance(data, dict):
            portal.update(retention_summary_for_display(data.get('retention_summary'), now))
    except (OSError, URLError, ValueError, TypeError, KeyError):
        pass
    result['portal'] = portal
    result['car-care'] = car_backup_summary(k8s_client, now)
    return result

if __name__ == "__main__":
    main()
