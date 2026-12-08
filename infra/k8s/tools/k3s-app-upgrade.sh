#!/usr/bin/env bash
set -o pipefail

NAMESPACE="personal-server"
PORTAL_HEALTH_URL="https://len.pe.kr/health"
BOOK_HEALTH_URL="https://books.len.pe.kr/health"
YOUTUBE_HEALTH_URL="https://memo.len.pe.kr/health"
TRADE_HEALTH_URL="https://trades.len.pe.kr/health"
KUBECTL_REQUEST_TIMEOUT="15s"
CURL_CONNECT_TIMEOUT_SECONDS="5"
CURL_MAX_TIME_SECONDS="15"

fail() {
  printf 'k3s_app_upgrade=FAIL: %s\n' "$*" >&2
  exit 1
}

usage() {
  printf 'Usage: %s --check --app <portal-web|crawler-worker|book-memo|youtube-memo|trade-results> --image <canonical-digest-ref>\n' "$0" >&2
  printf '       %s --go --app <portal-web|crawler-worker|book-memo|youtube-memo|trade-results> --image <canonical-digest-ref> --expected-current-image <current-ref>\n' "$0" >&2
  exit 2
}

mode=""
app=""
image=""
expected_current_image=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --app|--image|--expected-current-image)
      [ "$#" -ge 2 ] && [[ "$2" != --* ]] || fail "$1 requires a value" ;;
  esac
  case "$1" in
    --check|--go) [ -z "$mode" ] || fail "only one mode is allowed"; mode="$1"; shift ;;
    --app) app="$2"; shift 2 ;;
    --image) image="$2"; shift 2 ;;
    --expected-current-image) expected_current_image="$2"; shift 2 ;;
    --help) usage ;;
    *) fail "unsupported option: $1" ;;
  esac
done

[ -n "$mode" ] || fail "--check or --go is required"
data_claim=""
data_path=""
public_health_url=""
case "$app" in
  portal-web) container_name="portal-web"; service_port="8000"; public_health_url="$PORTAL_HEALTH_URL" ;;
  crawler-worker) container_name="crawler-worker"; service_port="8001" ;;
  book-memo) container_name="book-memo"; service_port="8003"; public_health_url="$BOOK_HEALTH_URL" ;;
  youtube-memo)
    container_name="youtube-memo"; service_port="8002"; public_health_url="$YOUTUBE_HEALTH_URL"
    data_claim="youtube-memo-data"; data_path="/data/youtube-memo" ;;
  trade-results)
    container_name="trade-results"; service_port="8004"; public_health_url="$TRADE_HEALTH_URL"
    data_claim="trade-results-data"; data_path="/data/trade-results" ;;
  *) fail "unsupported app" ;;
esac

[ -n "$image" ] || fail "--image is required"
expected_image_prefix="docker.io/library/personal-server-$app@sha256:"
case "$image" in
  "$expected_image_prefix"*) ;;
  *) fail "image must be the canonical immutable digest for $app" ;;
esac
[[ "${image#"$expected_image_prefix"}" =~ ^[0-9a-f]{64}$ ]] ||
  fail "image must be an immutable sha256 digest"
[ "$mode" != "--go" ] || [ -n "$expected_current_image" ] ||
  fail "--expected-current-image is required with --go"

kube() {
  sudo -n k3s kubectl -n "$NAMESPACE" --request-timeout="$KUBECTL_REQUEST_TIMEOUT" "$@"
}

read_deployment_image() {
  python3 - "$container_name" "$service_port" "$app" "$data_claim" "$data_path" 3<<<"$1" <<'PY'
import json
import sys
container_name, expected_port, app, data_claim, data_path = sys.argv[1:]
with open(3) as source:
    deployment = json.load(source)
spec = deployment.get("spec", {})
status = deployment.get("status", {})
pod = spec.get("template", {}).get("spec", {})
containers = pod.get("containers", [])
if spec.get("replicas") != 1 or status.get("readyReplicas") != 1 or status.get("availableReplicas") != 1:
    sys.exit(1)
if len(containers) != 1:
    sys.exit(1)
if app == "book-memo":
    data_claim, data_path = "book-memo-data", "/data/book-memo"
if data_claim:
    data_volumes = [volume for volume in pod.get("volumes", []) if
        volume.get("persistentVolumeClaim", {}).get("claimName") == data_claim
    ]
    if spec.get("strategy", {}).get("type") != "Recreate" or len(data_volumes) != 1:
        sys.exit(1)
    data_mounts = [mount for mount in containers[0].get("volumeMounts", []) if
        mount.get("name") == data_volumes[0].get("name")
    ]
    if len(data_mounts) != 1 or data_mounts[0].get("mountPath") != data_path or data_mounts[0].get("readOnly") is True:
        sys.exit(1)
container = containers[0]
if app in {"youtube-memo", "trade-results"}:
    if (data_volumes[0]["persistentVolumeClaim"].get("readOnly") is True
            or "subPath" in data_mounts[0] or "subPathExpr" in data_mounts[0]
            or container.get("imagePullPolicy") != "Never"
            or not deployment.get("metadata", {}).get("uid")):
        sys.exit(1)
if app == "trade-results":
    probe = container.get("readinessProbe", {}).get("httpGet", {})
    if probe.get("path") != "/ready" or str(probe.get("port")) not in {"http", expected_port}:
        sys.exit(1)
if container.get("name") != container_name:
    sys.exit(1)
if not any(port.get("name") == "http" and str(port.get("containerPort")) == expected_port for port in container.get("ports", [])):
    sys.exit(1)
image = container.get("image")
if not isinstance(image, str) or not image:
    sys.exit(1)
print(image)
PY
}

verify_containerd_image() {
  local image_ref="$1"
  sudo -n k3s ctr images list | awk -v image="$image_ref" -v digest="${image_ref##*@}" '
    $1 == image {
      count++
      if ($3 == digest) matching_digest++
      for (field = 4; field <= NF; field++) if ($field ~ /(^|,)linux\/amd64(,|$)/) amd64 = 1
    }
    END { exit !(count == 1 && matching_digest == 1 && amd64) }
  '
}

verify_single_pvc_writer() {
  local pod_name="$1"
  local pvc_json pods_json
  pvc_json="$(kube get pvc "$data_claim" -o json)" || return 1
  pods_json="$(kube get pods -o json)" || return 1
  python3 - "$data_claim" "$pod_name" 3<<<"$pvc_json" 4<<<"$pods_json" <<'PY'
import json
import sys
claim, pod_name = sys.argv[1:]
with open(3) as source:
    pvc = json.load(source)
with open(4) as source:
    pods = json.load(source)
if (pvc.get("status", {}).get("phase") != "Bound"
        or pvc.get("spec", {}).get("accessModes") != ["ReadWriteOnce"]
        or not pvc.get("spec", {}).get("volumeName")
        or pvc.get("metadata", {}).get("deletionTimestamp")):
    sys.exit(1)
writers = []
for pod in pods.get("items", []):
    if pod.get("status", {}).get("phase") in {"Succeeded", "Failed"}:
        continue
    spec = pod.get("spec", {})
    writable_volumes = {
        volume["name"] for volume in spec.get("volumes", [])
        if volume.get("persistentVolumeClaim", {}).get("claimName") == claim
        and not volume["persistentVolumeClaim"].get("readOnly", False)
    }
    containers = spec.get("containers", []) + spec.get("initContainers", []) + spec.get("ephemeralContainers", [])
    if any(
        (mount.get("name") in writable_volumes and not mount.get("readOnly", False))
        for container in containers for mount in container.get("volumeMounts", [])
    ) or any(
        device.get("name") in writable_volumes
        for container in containers for device in container.get("volumeDevices", [])
    ):
        if pod.get("metadata", {}).get("deletionTimestamp"):
            sys.exit(1)
        writers.append(pod.get("metadata", {}).get("name"))
sys.exit(writers != [pod_name])
PY
}

verify_service_endpoint() {
  local required_pod_name="$1"
  local service_json endpoints_json
  service_json="$(kube get service "$app" -o json)" || return 1
  endpoints_json="$(kube get endpoints "$app" -o json)" || return 1
  python3 - "$service_port" "$required_pod_name" <<'PY' "$service_json" "$endpoints_json"
import json
import sys
expected_port, required_pod_name, service_payload, endpoints_payload = sys.argv[1:]
service = json.loads(service_payload)
endpoints = json.loads(endpoints_payload)
ports = service.get("spec", {}).get("ports", [])
if (service.get("spec", {}).get("type") not in {"ClusterIP", "NodePort"} or not service.get("spec", {}).get("clusterIP") or not any(port.get("name") == "http" and str(port.get("port")) == expected_port and port.get("targetPort") == "http" for port in ports)):
    sys.exit(1)
for subset in endpoints.get("subsets", []):
    for address in subset.get("addresses", []):
        for port in subset.get("ports", []):
            target_ref = address.get("targetRef", {})
            if (
                address.get("ip")
                and str(port.get("port")) == expected_port
                and (
                    not required_pod_name
                    or (
                        target_ref.get("kind") == "Pod"
                        and target_ref.get("name") == required_pod_name
                    )
                )
            ):
                print("http://%s:%s/health" % (address["ip"], expected_port))
                sys.exit(0)
sys.exit(1)
PY
}

ready_pod_name() {
  local expected_image="$1"
  local pods_json
  pods_json="$(kube get pods -l "app.kubernetes.io/name=$app" -o json)" || return 1
  python3 - "$container_name" "$expected_image" "$pods_json" <<'PY'
import json
import sys
container_name, expected_image, pods_payload = sys.argv[1:]
for pod in json.loads(pods_payload).get("items", []):
    if pod.get("status", {}).get("phase") != "Running":
        continue
    statuses = pod.get("status", {}).get("containerStatuses", [])
    if any(
        item.get("name") == container_name
        and item.get("ready") is True
        and (item.get("image") == expected_image or item.get("imageID") == expected_image)
        for item in statuses
    ):
        print(pod.get("metadata", {}).get("name", ""))
        sys.exit(0)
sys.exit(1)
PY
}

preflight() {
  deployment_json="$(kube get deployment "$app" -o json)" || return 1
  current_image="$(read_deployment_image "$deployment_json")" || return 1
  verify_service_endpoint "" >/dev/null || return 1
}

patch_image() {
  local from_image="$1"
  local to_image="$2"
  local patch
  patch="$(python3 - "$from_image" "$to_image" "$data_claim" 3<<<"$deployment_json" <<'PY'
import json
import sys
from_image, to_image, data_claim = sys.argv[1:]
path = "/spec/template/spec/containers/0/image"
if data_claim:
    with open(3) as source:
        deployment = json.load(source)
    spec = deployment["spec"]
    spec["template"]["spec"]["containers"][0]["image"] = from_image
    guards = [
        {"op": "test", "path": "/metadata/uid", "value": deployment["metadata"]["uid"]},
        {"op": "test", "path": "/spec", "value": spec},
    ]
else:
    guards = [{"op": "test", "path": path, "value": from_image}]
print(json.dumps(guards + [{"op": "replace", "path": path, "value": to_image}], separators=(",", ":")))
PY
)" || return 1
  if [ -n "$data_claim" ]; then
    kube patch deployment "$app" --type=json --patch-file /dev/stdin <<<"$patch" >/dev/null 2>&1
  else
    kube patch deployment "$app" --type=json --patch "$patch"
  fi
}

internal_health() {
  local expected_image="$1"
  local pod_name endpoint_url
  pod_name="$(ready_pod_name "$expected_image")" || return 1
  [ -n "$pod_name" ] || return 1
  endpoint_url="$(verify_service_endpoint "$pod_name")" || return 1
  if [ -n "$data_claim" ]; then
    verify_single_pvc_writer "$pod_name" || return 1
  fi
  curl --disable --noproxy '*' --fail --silent --connect-timeout "$CURL_CONNECT_TIMEOUT_SECONDS" \
    --max-time "$CURL_MAX_TIME_SECONDS" "$endpoint_url" >/dev/null || return 1
  if [ "$app" = "trade-results" ]; then
    curl --disable --noproxy '*' --silent --connect-timeout "$CURL_CONNECT_TIMEOUT_SECONDS" \
      --max-time "$CURL_MAX_TIME_SECONDS" --max-filesize 16384 --write-out '\n%{http_code}' \
      "${endpoint_url%/health}/ready" | python3 -c '
import json
import sys
body, _, status = sys.stdin.read().rpartition("\n")
try:
    value = json.loads(body)
except (ValueError, TypeError):
    sys.exit(1)
sys.exit(status != "200" or not isinstance(value, dict)
         or value.get("service") != "trade-results" or value.get("status") != "ready")
'
  fi
}

runtime_health() {
  local expected_image="$1"
  local status probe
  internal_health "$expected_image" || return 1

  if [ -n "$public_health_url" ]; then
    for probe in 1 2 3; do
      status="$(curl --disable --silent --show-error --connect-timeout "$CURL_CONNECT_TIMEOUT_SECONDS" \
        --max-time "$CURL_MAX_TIME_SECONDS" --output /dev/null --write-out '%{http_code}' \
        "$public_health_url")" || return 1
      [ "$status" = "200" ] || return 1
      [ "$probe" = 3 ] || sleep 10
    done
  fi
}

rollout_and_health() {
  local expected_image="$1"
  kube rollout status "deployment/$app" --timeout=120s >/dev/null || return 1
  runtime_health "$expected_image"
}

verify_containerd_image "$image" || fail "containerd target manifest digest or linux/amd64 preflight failed"
preflight || fail "deployment readiness or Service/Endpoint preflight failed"
if [ -n "$data_claim" ]; then
  case "$current_image" in
    "$expected_image_prefix"*) ;;
    *) fail "running image is not the canonical rollback reference" ;;
  esac
  [[ "${current_image#"$expected_image_prefix"}" =~ ^[0-9a-f]{64}$ ]] ||
    fail "running image is not the canonical rollback reference"
  verify_containerd_image "$current_image" || fail "rollback image is not available as a verified linux/amd64 digest"
fi

if [ "$mode" = "--check" ]; then
  runtime_health "$current_image" || fail "active application health verification failed"
  printf 'k3s_app_upgrade=PASS mode=check app=%s image=%s\n' "$app" "$image"
  exit 0
fi

[ "$current_image" = "$expected_current_image" ] || fail "expected current image mismatch"
deployment_json="$(kube get deployment "$app" -o json)" || fail "deployment disappeared before patch"
current_image="$(read_deployment_image "$deployment_json")" || fail "deployment readiness preflight changed before patch"
[ "$current_image" = "$expected_current_image" ] || fail "expected current image mismatch"
if [ -n "$data_claim" ]; then
  internal_health "$current_image" || fail "current application readiness or single PVC writer preflight failed"
fi

patch_image "$current_image" "$image" || fail "target image patch failed; rollback was not attempted"
if rollout_and_health "$image"; then
  printf 'k3s_app_upgrade=PASS mode=go app=%s image=%s\n' "$app" "$image"
  exit 0
fi

if ! patch_image "$image" "$current_image"; then
  printf 'k3s_app_upgrade=FAIL: target rollout or health failed; rollback=FAIL\n' >&2
  exit 1
fi
if ! rollout_and_health "$current_image"; then
  printf 'k3s_app_upgrade=FAIL: target rollout or health failed; rollback=FAIL\n' >&2
  exit 1
fi

printf 'k3s_app_upgrade=FAIL: target rollout or health failed; rollback=PASS\n' >&2
exit 1
