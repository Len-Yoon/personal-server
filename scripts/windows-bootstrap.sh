#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="${1:-/mnt/c/personal-server}"
cd "$PROJECT_ROOT"
# WSL instances on this host all target the same legacy Docker/K3s services.
protected_authority=
if [[ "${OSTYPE:-}" == linux* ]] && /usr/bin/grep -qi microsoft /proc/sys/kernel/osrelease; then
  [[ "$(pwd -P)" == /mnt/c/personal-server ]] || {
    printf '%s\n' 'legacy_bootstrap_root_rejected' >&2
    exit 1
  }
  protected_authority=/mnt/c/ProgramData/N100HA-Cutover
fi
legacy_state="$PWD/data"
legacy_lock="$legacy_state/ha-legacy-bootstrap.lock"
legacy_owner="$legacy_state/ha-controller-owner.json"
if [[ ! -e "$legacy_state" && ! -L "$legacy_state" ]]; then
  mkdir -- "$legacy_state" 2>/dev/null || [[ -d "$legacy_state" ]]
fi
[[ -d "$legacy_state" && ! -L "$legacy_state" && -x "$legacy_state" && ! -L "$legacy_lock" &&
   ( ! -e "$legacy_lock" || -f "$legacy_lock" ) ]] || exit 1
# A child locks the same open description, which remains open in this shell
# across the entire bootstrap, including foreground native commands.
exec 9>>"$legacy_lock"
/usr/bin/env python3 -c '
import fcntl, os, stat, sys
fd, path = int(sys.argv[1]), sys.argv[2]
f = os.fstat(fd)
p = os.stat(path, follow_symlinks=False)
if not stat.S_ISREG(f.st_mode) or (f.st_dev, f.st_ino) != (p.st_dev, p.st_ino):
    sys.exit(1)
try:
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
except OSError:
    sys.exit(1)
' 9 "$legacy_lock" || {
  printf '%s\n' 'legacy_bootstrap_admission_closed' >&2
  exit 1
}
if [[ -e "$legacy_owner" || -L "$legacy_owner" ]]; then
  printf '%s\n' 'legacy_bootstrap_owned_by_ha' >&2
  exit 1
fi
if [[ -n "$protected_authority" ]]; then
  # Directory enumeration works with list-only NTFS rights and separates an
  # absent marker from inaccessible storage.
  /usr/bin/env python3 -c '
import os, pathlib, sys
path = pathlib.Path(sys.argv[1])
with os.scandir(path.parent) as items:
    matches = [item for item in items if item.name.casefold() == path.name.casefold()]
if not matches:
    sys.exit(0)
if len(matches) != 1 or matches[0].is_symlink() or not matches[0].is_dir(follow_symlinks=False):
    sys.exit(2)
with os.scandir(matches[0].path) as items:
    if any(item.name.casefold() == "ha-controller-owner.json" for item in items):
        sys.exit(1)
' "$protected_authority" || {
    printf '%s\n' 'legacy_bootstrap_authority_untrusted_or_owned' >&2
    exit 1
  }
fi
source "$SCRIPT_DIR/runtime-service-state.sh"
CAR_CARE_EGRESS_HOLD_OVERRIDE=
if [[ -n "$protected_authority" ]]; then
  # Hold creation and release take the exclusive side of the fd 9 lock above.
  car_care_egress_state="$(/usr/bin/python3 -I -B "$SCRIPT_DIR/runtime-service-state-reader.py" --car-egress-hold)"
  case "$car_care_egress_state" in
    held)
      CAR_CARE_EGRESS_HOLD_OVERRIDE="$PROJECT_ROOT/infra/k8s/host/docker-compose.car-egress-hold.yml"
      [[ -f "$CAR_CARE_EGRESS_HOLD_OVERRIDE" && ! -L "$CAR_CARE_EGRESS_HOLD_OVERRIDE" && -r "$CAR_CARE_EGRESS_HOLD_OVERRIDE" ]] || {
        printf '%s\n' 'car_egress_hold_override_unavailable' >&2
        exit 1
      }
      ;;
    clear) ;;
    *) exit 1 ;;
  esac
fi
{
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] bootstrap start"
  echo "pwd=$(pwd)"
  echo "cloudflared_path=$(command -v cloudflared || true)"
  echo "config_exists=$([ -f ~/.cloudflared/config.yml ] && echo yes || echo no)"
} >> /tmp/windows-bootstrap-trace.log

load_project_env_value() {
  local key="$1"
  local value
  if [ -n "${!key:-}" ] || [ ! -f .env ]; then
    return 0
  fi
  value="$(sed -n "s/^${key}=//p" .env | head -n 1)"
  if [ -n "$value" ]; then
    export "$key=$value"
  fi
}

load_project_env_value DATA_ROOT
load_project_env_value BACKUP_PATH
load_project_env_value BACKUP_RETENTION_DAYS
load_project_env_value BACKUP_INCLUDE_FILES
load_project_env_value BACKUP_STALE_SECONDS
load_project_env_value SECURITY_LOG_PATH
load_project_env_value SECURITY_LOG_TIMEZONE
load_project_env_value SECURITY_LOG_RETENTION_DAYS
load_project_env_value NEWS_ARCHIVE_PATH
load_project_env_value NEWS_RETENTION_DAYS
load_project_env_value HOST_METRICS_PATH
load_project_env_value HOST_METRICS_STALE_SECONDS
load_project_env_value HOMEOPS_SCHEDULER_SECRET

normalize_project_path() {
  local key="$1"
  local value="${!key:-}"
  case "$value" in
    /data/*)
      export "$key=$PROJECT_ROOT/data/${value#/data/}"
      ;;
    /app/data/*)
      export "$key=$PROJECT_ROOT/data/${value#/app/data/}"
      ;;
  esac
}

normalize_project_path DATA_ROOT
normalize_project_path BACKUP_PATH
normalize_project_path SECURITY_LOG_PATH
normalize_project_path NEWS_ARCHIVE_PATH
normalize_project_path HOST_METRICS_PATH

PORTAL_RUNTIME_MARKER="${PORTAL_RUNTIME_MARKER:-$PROJECT_ROOT/data/portal-runtime.mode}"
PORTAL_RUNTIME_MODE="compose"
PORTAL_SCAN_URL=""
RUN_MAINTENANCE=1
PORTAL_BRIDGE_COMPOSE_FILE="${PORTAL_BRIDGE_COMPOSE_FILE:-$PROJECT_ROOT/docker-compose.portal-bridge.yml}"
CRAWLER_WORKER_RUNTIME_MODE=compose
YOUTUBE_MEMO_RUNTIME_MODE=compose
BOOK_MEMO_RUNTIME_MODE=compose

runtime_service_mode() {
  case "$1" in
    crawler-worker) printf '%s\n' "$CRAWLER_WORKER_RUNTIME_MODE" ;;
    youtube-memo) printf '%s\n' "$YOUTUBE_MEMO_RUNTIME_MODE" ;;
    book-memo) printf '%s\n' "$BOOK_MEMO_RUNTIME_MODE" ;;
    *) return 1 ;;
  esac
}

all_crawler_services_compose() {
  [ "$CRAWLER_WORKER_RUNTIME_MODE" = compose ] && [ "$YOUTUBE_MEMO_RUNTIME_MODE" = compose ] && [ "$BOOK_MEMO_RUNTIME_MODE" = compose ]
}

set_cutover_homeops_lists() {
  local service
  HOMEOPS_DOCKER_MANAGED_SERVICES="system-agent"
  EXPECTED_CONTAINERS=""
  for service in crawler-worker youtube-memo book-memo; do
    if [ "$(runtime_service_mode "$service")" = compose ]; then
      HOMEOPS_DOCKER_MANAGED_SERVICES+=",$service"
      EXPECTED_CONTAINERS+="${EXPECTED_CONTAINERS:+,}$service"
    fi
  done
  HOMEOPS_DOCKER_MANAGED_SERVICES+=",caddy,homeops-executor"
  EXPECTED_CONTAINERS+="${EXPECTED_CONTAINERS:+,}system-agent"
  export HOMEOPS_DOCKER_MANAGED_SERVICES EXPECTED_CONTAINERS
}

set_compose_homeops_lists() {
  set_cutover_homeops_lists
  HOMEOPS_DOCKER_MANAGED_SERVICES="portal-web,$HOMEOPS_DOCKER_MANAGED_SERVICES"
  EXPECTED_CONTAINERS="portal-web,$EXPECTED_CONTAINERS"
  export HOMEOPS_DOCKER_MANAGED_SERVICES EXPECTED_CONTAINERS
}

load_runtime_service_modes() {
  local state row service mode
  state="$(load_service_runtime_state "$PROJECT_ROOT")" || return 1
  while IFS='=' read -r service mode; do
    if [[ "$service" == crawler-worker || "$service" == youtube-memo || "$service" == book-memo ]]; then
      case "$service" in
        crawler-worker) CRAWLER_WORKER_RUNTIME_MODE="$mode" ;;
        youtube-memo) YOUTUBE_MEMO_RUNTIME_MODE="$mode" ;;
        book-memo) BOOK_MEMO_RUNTIME_MODE="$mode" ;;
      esac
    else
      echo "Invalid crawler runtime state" >> /tmp/windows-bootstrap-trace.log
      return 1
    fi
  done <<< "$state"
}

load_portal_runtime_mode() {
  local mode
  if [ ! -f "$PORTAL_RUNTIME_MARKER" ]; then
    return 0
  fi
  mode=$(tr -d '[:space:]' < "$PORTAL_RUNTIME_MARKER")
  case "$mode" in
    compose|cutover|k3s) PORTAL_RUNTIME_MODE="$mode" ;;
    *)
      echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Invalid portal runtime marker; preserving Portal writer boundary" >> /tmp/windows-bootstrap-trace.log
      PORTAL_RUNTIME_MODE="cutover"
      ;;
  esac
}

require_portal_state_ready() {
  local state_directory="$PROJECT_ROOT/data/portal-web-state"
  if [ -f "$state_directory/homeops.sqlite3" ] && python3 -c 'import sqlite3,sys; connection=sqlite3.connect(sys.argv[1]); result=connection.execute("PRAGMA quick_check").fetchone()[0]; connection.close(); sys.exit(result != "ok")' "$state_directory/homeops.sqlite3"; then
    return 0
  fi
  echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Portal state migration is required before Compose Portal can start" >> /tmp/windows-bootstrap-trace.log
  return 1
}

validate_docker_bridge_gateway() {
  local actual_gateway
  [ -f "$PORTAL_BRIDGE_COMPOSE_FILE" ] || {
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Portal bridge Compose override is missing" >> /tmp/windows-bootstrap-trace.log
    return 1
  }
  actual_gateway=$(docker network inspect bridge --format '{{range .IPAM.Config}}{{.Gateway}}{{end}}') || return 1
  if ! python3 -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$actual_gateway" >/dev/null 2>&1; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Docker bridge gateway is invalid" >> /tmp/windows-bootstrap-trace.log
    return 1
  fi
  if [ -n "${DOCKER_BRIDGE_GATEWAY:-}" ] && [ "$DOCKER_BRIDGE_GATEWAY" != "$actual_gateway" ]; then
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Configured Docker bridge gateway does not match active bridge" >> /tmp/windows-bootstrap-trace.log
    return 1
  fi
  export DOCKER_BRIDGE_GATEWAY="$actual_gateway"
}

resolve_book_memo_caddy_upstream() {
  local namespace desired ready available service_selector service_cluster_ip service_port service_target_port endpoint_addresses endpoint_ports pvc_phase

  if [[ "$BOOK_MEMO_RUNTIME_MODE" != k3s ]]; then
    export BOOK_MEMO_UPSTREAM="book-memo:8003"
    return 0
  fi

  namespace="${K3S_NAMESPACE:-personal-server}"
  desired=$(sudo -n k3s kubectl -n "$namespace" get deployment/book-memo -o jsonpath='{.spec.replicas}') || return 1
  ready=$(sudo -n k3s kubectl -n "$namespace" get deployment/book-memo -o jsonpath='{.status.readyReplicas}') || return 1
  available=$(sudo -n k3s kubectl -n "$namespace" get deployment/book-memo -o jsonpath='{.status.availableReplicas}') || return 1
  [[ "$desired" =~ ^[0-9]+$ && "$desired" -ge 1 && "$ready" == "$desired" && "$available" == "$desired" ]] || {
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] K3s Book Memo Deployment is not ready; refusing to recreate Caddy" >> /tmp/windows-bootstrap-trace.log
    return 1
  }
  sudo -n k3s kubectl -n "$namespace" rollout status deployment/book-memo --timeout="${K3S_ROLLOUT_TIMEOUT:-120s}" || return 1
  service_selector=$(sudo -n k3s kubectl -n "$namespace" get service/book-memo -o jsonpath='{.spec.selector.app\.kubernetes\.io/name}') || return 1
  service_cluster_ip=$(sudo -n k3s kubectl -n "$namespace" get service/book-memo -o jsonpath='{.spec.clusterIP}') || return 1
  service_port=$(sudo -n k3s kubectl -n "$namespace" get service/book-memo -o jsonpath='{.spec.ports[0].port}') || return 1
  service_target_port=$(sudo -n k3s kubectl -n "$namespace" get service/book-memo -o jsonpath='{.spec.ports[0].targetPort}') || return 1
  endpoint_addresses=$(sudo -n k3s kubectl -n "$namespace" get endpoints/book-memo -o jsonpath='{.subsets[*].addresses[*].ip}') || return 1
  endpoint_ports=$(sudo -n k3s kubectl -n "$namespace" get endpoints/book-memo -o jsonpath='{.subsets[*].ports[*].port}') || return 1
  pvc_phase=$(sudo -n k3s kubectl -n "$namespace" get pvc/book-memo-data -o jsonpath='{.status.phase}') || return 1
  [[ "$service_selector" == book-memo && -n "$service_cluster_ip" && "$service_cluster_ip" != None && "$service_port" == 8003 && "$service_target_port" == http && -n "$endpoint_addresses" && "$endpoint_ports" == "$service_port" && "$pvc_phase" == Bound ]] || {
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] K3s Book Memo Service endpoint is not ready; refusing to recreate Caddy" >> /tmp/windows-bootstrap-trace.log
    return 1
  }
  export BOOK_MEMO_UPSTREAM="$service_cluster_ip:$service_port"
}

resolve_youtube_memo_caddy_upstream() {
  local namespace desired ready available service_selector service_cluster_ip service_port service_target_port endpoint_addresses endpoint_ports pvc_phase

  if [[ "$YOUTUBE_MEMO_RUNTIME_MODE" != k3s ]]; then
    export YOUTUBE_MEMO_UPSTREAM="youtube-memo:8002"
    return 0
  fi

  namespace="${K3S_NAMESPACE:-personal-server}"
  desired=$(sudo -n k3s kubectl -n "$namespace" get deployment/youtube-memo -o jsonpath='{.spec.replicas}') || return 1
  ready=$(sudo -n k3s kubectl -n "$namespace" get deployment/youtube-memo -o jsonpath='{.status.readyReplicas}') || return 1
  available=$(sudo -n k3s kubectl -n "$namespace" get deployment/youtube-memo -o jsonpath='{.status.availableReplicas}') || return 1
  [[ "$desired" =~ ^[0-9]+$ && "$desired" -ge 1 && "$ready" == "$desired" && "$available" == "$desired" ]] || {
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] K3s YouTube Memo Deployment is not ready; refusing to recreate Caddy" >> /tmp/windows-bootstrap-trace.log
    return 1
  }
  sudo -n k3s kubectl -n "$namespace" rollout status deployment/youtube-memo --timeout="${K3S_ROLLOUT_TIMEOUT:-120s}" || return 1
  service_selector=$(sudo -n k3s kubectl -n "$namespace" get service/youtube-memo -o jsonpath='{.spec.selector.app\.kubernetes\.io/name}') || return 1
  service_cluster_ip=$(sudo -n k3s kubectl -n "$namespace" get service/youtube-memo -o jsonpath='{.spec.clusterIP}') || return 1
  service_port=$(sudo -n k3s kubectl -n "$namespace" get service/youtube-memo -o jsonpath='{.spec.ports[0].port}') || return 1
  service_target_port=$(sudo -n k3s kubectl -n "$namespace" get service/youtube-memo -o jsonpath='{.spec.ports[0].targetPort}') || return 1
  endpoint_addresses=$(sudo -n k3s kubectl -n "$namespace" get endpoints/youtube-memo -o jsonpath='{.subsets[*].addresses[*].ip}') || return 1
  endpoint_ports=$(sudo -n k3s kubectl -n "$namespace" get endpoints/youtube-memo -o jsonpath='{.subsets[*].ports[*].port}') || return 1
  pvc_phase=$(sudo -n k3s kubectl -n "$namespace" get pvc/youtube-memo-data -o jsonpath='{.status.phase}') || return 1
  [[ "$service_selector" == youtube-memo && -n "$service_cluster_ip" && "$service_cluster_ip" != None && "$service_port" == 8002 && "$service_target_port" == http && -n "$endpoint_addresses" && "$endpoint_ports" == "$service_port" && "$pvc_phase" == Bound ]] || {
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] K3s YouTube Memo Service endpoint is not ready; refusing to recreate Caddy" >> /tmp/windows-bootstrap-trace.log
    return 1
  }
  export YOUTUBE_MEMO_UPSTREAM="$service_cluster_ip:$service_port"
}

resolve_crawler_worker_caddy_upstream() {
  local namespace desired ready available service_selector service_cluster_ip service_port service_target_port endpoint_addresses endpoint_ports pvc_phase

  if [[ "$CRAWLER_WORKER_RUNTIME_MODE" != k3s ]]; then
    export CRAWLER_WORKER_UPSTREAM="crawler-worker:8001"
    return 0
  fi

  namespace="${K3S_NAMESPACE:-personal-server}"
  desired=$(sudo -n k3s kubectl -n "$namespace" get deployment/crawler-worker -o jsonpath='{.spec.replicas}') || return 1
  ready=$(sudo -n k3s kubectl -n "$namespace" get deployment/crawler-worker -o jsonpath='{.status.readyReplicas}') || return 1
  available=$(sudo -n k3s kubectl -n "$namespace" get deployment/crawler-worker -o jsonpath='{.status.availableReplicas}') || return 1
  [[ "$desired" =~ ^[0-9]+$ && "$desired" -ge 1 && "$ready" == "$desired" && "$available" == "$desired" ]] || {
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] K3s Crawler Worker Deployment is not ready; refusing to recreate Caddy" >> /tmp/windows-bootstrap-trace.log
    return 1
  }
  sudo -n k3s kubectl -n "$namespace" rollout status deployment/crawler-worker --timeout="${K3S_ROLLOUT_TIMEOUT:-120s}" || return 1
  service_selector=$(sudo -n k3s kubectl -n "$namespace" get service/crawler-worker -o jsonpath='{.spec.selector.app\.kubernetes\.io/name}') || return 1
  service_cluster_ip=$(sudo -n k3s kubectl -n "$namespace" get service/crawler-worker -o jsonpath='{.spec.clusterIP}') || return 1
  service_port=$(sudo -n k3s kubectl -n "$namespace" get service/crawler-worker -o jsonpath='{.spec.ports[0].port}') || return 1
  service_target_port=$(sudo -n k3s kubectl -n "$namespace" get service/crawler-worker -o jsonpath='{.spec.ports[0].targetPort}') || return 1
  endpoint_addresses=$(sudo -n k3s kubectl -n "$namespace" get endpoints/crawler-worker -o jsonpath='{.subsets[*].addresses[*].ip}') || return 1
  endpoint_ports=$(sudo -n k3s kubectl -n "$namespace" get endpoints/crawler-worker -o jsonpath='{.subsets[*].ports[*].port}') || return 1
  pvc_phase=$(sudo -n k3s kubectl -n "$namespace" get pvc/crawler-worker-data -o jsonpath='{.status.phase}') || return 1
  [[ "$service_selector" == crawler-worker && -n "$service_cluster_ip" && "$service_cluster_ip" != None && "$service_port" == 8001 && "$service_target_port" == http && -n "$endpoint_addresses" && "$endpoint_ports" == "$service_port" && "$pvc_phase" == Bound ]] || {
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] K3s Crawler Worker Service endpoint is not ready; refusing to recreate Caddy" >> /tmp/windows-bootstrap-trace.log
    return 1
  }
  export CRAWLER_WORKER_UPSTREAM="$service_cluster_ip:$service_port"
}

start_runtime_services() {
  local compose_services
  local -a base_compose=(docker compose -f docker-compose.yml -f docker-compose.n100.yml)
  local -a bridge_compose
  load_portal_runtime_mode
  if [[ "$PORTAL_RUNTIME_MODE" == cutover || "$PORTAL_RUNTIME_MODE" == k3s ]]; then
    bridge_compose=("${base_compose[@]}" -f "$PORTAL_BRIDGE_COMPOSE_FILE")
    if [[ -n "${CAR_CARE_EGRESS_HOLD_OVERRIDE:-}" ]]; then
      bridge_compose+=(-f "$CAR_CARE_EGRESS_HOLD_OVERRIDE")
    fi
  fi
  if [[ -n "${CAR_CARE_EGRESS_HOLD_OVERRIDE:-}" ]]; then
    base_compose+=(-f "$CAR_CARE_EGRESS_HOLD_OVERRIDE")
  fi
  case "$PORTAL_RUNTIME_MODE" in
    compose)
      require_portal_state_ready
      export HOMEOPS_DOCKER_MANAGED_SERVICES="${HOMEOPS_DOCKER_MANAGED_SERVICES:-portal-web,system-agent,crawler-worker,youtube-memo,book-memo,caddy,homeops-executor}"
      export EXPECTED_CONTAINERS="${EXPECTED_CONTAINERS:-portal-web,crawler-worker,youtube-memo,book-memo,system-agent}"
      if all_crawler_services_compose; then
        resolve_crawler_worker_caddy_upstream
        resolve_book_memo_caddy_upstream
        resolve_youtube_memo_caddy_upstream
        docker compose -f docker-compose.yml -f docker-compose.n100.yml build caddy
        "${base_compose[@]}" up -d \
          portal-web homeops-executor system-agent crawler-worker youtube-memo book-memo car-care-worker caddy
      else
        set_compose_homeops_lists
        compose_services="homeops-executor system-agent car-care-worker"
        for service in crawler-worker youtube-memo book-memo; do
          if [ "$(runtime_service_mode "$service")" = compose ]; then compose_services+=" $service"; fi
        done
        "${base_compose[@]}" up -d \
          portal-web $compose_services
        resolve_crawler_worker_caddy_upstream
        resolve_book_memo_caddy_upstream
        resolve_youtube_memo_caddy_upstream
        docker compose -f docker-compose.yml -f docker-compose.n100.yml up -d --build --no-deps caddy
      fi
      PORTAL_SCAN_URL="http://127.0.0.1:8000/internal/homeops/scan"
      ;;
    cutover)
      validate_docker_bridge_gateway
      if all_crawler_services_compose; then
        export HOMEOPS_DOCKER_MANAGED_SERVICES="system-agent,crawler-worker,youtube-memo,book-memo,caddy,homeops-executor"
        export EXPECTED_CONTAINERS="crawler-worker,youtube-memo,book-memo,system-agent"
      else
        set_cutover_homeops_lists
      fi
      compose_services="homeops-executor system-agent car-care-worker"
      for service in crawler-worker youtube-memo book-memo; do
        if [ "$(runtime_service_mode "$service")" = compose ]; then compose_services+=" $service"; fi
      done
      python3 "$SCRIPT_DIR/homeops-auth-run.py" --runtime-mode "$PORTAL_RUNTIME_MODE" -- \
        "${bridge_compose[@]}" up -d --no-deps --force-recreate $compose_services
      resolve_crawler_worker_caddy_upstream
      resolve_book_memo_caddy_upstream
      resolve_youtube_memo_caddy_upstream
      "${bridge_compose[@]}" up -d --build --no-deps caddy
      RUN_MAINTENANCE=0
      ;;
    k3s)
      validate_docker_bridge_gateway
      if all_crawler_services_compose; then
        export HOMEOPS_DOCKER_MANAGED_SERVICES="system-agent,crawler-worker,youtube-memo,book-memo,caddy,homeops-executor"
        export EXPECTED_CONTAINERS="crawler-worker,youtube-memo,book-memo,system-agent"
      else
        set_cutover_homeops_lists
      fi
      compose_services="homeops-executor system-agent car-care-worker"
      for service in crawler-worker youtube-memo book-memo; do
        if [ "$(runtime_service_mode "$service")" = compose ]; then compose_services+=" $service"; fi
      done
      python3 "$SCRIPT_DIR/homeops-auth-run.py" --runtime-mode "$PORTAL_RUNTIME_MODE" -- \
        "${bridge_compose[@]}" up -d --no-deps --force-recreate $compose_services
      resolve_crawler_worker_caddy_upstream
      resolve_book_memo_caddy_upstream
      resolve_youtube_memo_caddy_upstream
      # Production image builds belong to deployment, not host recovery.
      "${bridge_compose[@]}" up -d --no-build --pull never --no-deps caddy
      PORTAL_SCAN_URL="http://127.0.0.1:30080/internal/homeops/scan"
      ;;
  esac
}

run_daily_maintenance() {
  local marker=/tmp/personal-server-maintenance.last
  local today
  today="$(date +%F)"
  if [ -f "$marker" ] && [ "$(cat "$marker")" = "$today" ]; then
    return 0
  fi

  if python3 scripts/maintenance.py all >>/tmp/personal-server-maintenance.log 2>&1; then
    printf '%s\n' "$today" > "$marker"
  else
    echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Maintenance cleanup failed" >> /tmp/windows-bootstrap-trace.log
  fi
}

load_runtime_service_modes
start_runtime_services

if [ -n "${HOMEOPS_SCHEDULER_SECRET:-}" ] && [ -n "$PORTAL_SCAN_URL" ]; then
  curl --fail --silent --show-error --max-time 20 \
    -X POST "$PORTAL_SCAN_URL" \
    -H "X-HomeOps-Scheduler-Secret: ${HOMEOPS_SCHEDULER_SECRET}" \
    >> /tmp/homeops-scheduled-scan.log 2>&1 || echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] HomeOps scheduled scan failed" >> /tmp/windows-bootstrap-trace.log
fi

if [ "$RUN_MAINTENANCE" -eq 1 ]; then run_daily_maintenance; fi

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] cloudflared is managed by the Windows bootstrap process" >> /tmp/windows-bootstrap-trace.log
