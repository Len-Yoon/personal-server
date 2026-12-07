#!/usr/bin/env bash
set -Eeuo pipefail

RELEASE="personal-server-monitoring"
CHART="prometheus-community/kube-prometheus-stack"
NAMESPACE="monitoring"
VERSION="94.5.0"
UPGRADE_FROM="88.6.1"
CHART_SHA256="e55d5d2b3293cc6724c0a7296e523570c6146ef9b0c93166665b9b52b273f16b"
VALUES="infra/k8s/monitoring/values.n100.yaml"
RELEASE_VALUES="infra/k8s/monitoring/release.n100.yaml"
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PREFLIGHT_SCRIPT="${MONITORING_PREFLIGHT_SCRIPT:-$SCRIPT_DIR/monitoring-preflight.sh}"
POST_RENDERER="$SCRIPT_DIR/monitoring-dashboard-post-renderer.py"

renderer_ready() {
  [ -x "$POST_RENDERER" ] && python3 -c 'import yaml' >/dev/null 2>&1
}

existing_release_ready() {
  local status listing
  status=$(helm status "$RELEASE" --namespace "$NAMESPACE" --output json 2>/dev/null) || return 1
  printf '%s' "$status" | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if isinstance(d,dict) and d.get("name")=="personal-server-monitoring" and d.get("namespace")=="monitoring" and d.get("info",{}).get("status")=="deployed" else 1)' >/dev/null 2>&1 || return 1
  listing=$(helm list --namespace "$NAMESPACE" --all --filter '^personal-server-monitoring$' --output json 2>/dev/null) || return 1
  printf '%s' "$listing" | python3 -c '
import json
import sys

releases = json.load(sys.stdin)
if not isinstance(releases, list) or len(releases) != 1 or not isinstance(releases[0], dict):
    sys.exit(1)
release = releases[0]
if any(release.get(key) != value for key, value in {
    "name": "personal-server-monitoring", "namespace": "monitoring", "status": "deployed"
}.items()):
    sys.exit(1)
if release.get("chart") not in {f"kube-prometheus-stack-{version}" for version in sys.argv[1:]}:
    sys.exit(1)
' "$UPGRADE_FROM" "$VERSION" >/dev/null 2>&1
}

upgrade_release() (
  local workdir archive
  workdir=$(mktemp -d) || return 1
  trap 'rm -rf -- "$workdir"' EXIT
  archive="$workdir/kube-prometheus-stack-$VERSION.tgz"
  helm pull "$CHART" --version "$VERSION" --destination "$workdir" || return 1
  printf '%s  %s\n' "$CHART_SHA256" "$archive" | sha256sum --check --status || return 1
  helm show crds "$archive" > "$workdir/crds.yaml" || return 1
  [ "$(grep -c '^kind: CustomResourceDefinition$' "$workdir/crds.yaml")" -eq 10 ] || return 1

  local -a upgrade=(
    "$RELEASE" "$archive" --namespace "$NAMESPACE"
    --reset-then-reuse-values --values "$RELEASE_VALUES"
    --wait --timeout 10m --post-renderer "$POST_RENDERER"
  )
  # Helm 3's --hide-secret inserts comment-only documents before post-rendering.
  # Keep the regular manifest stream intact and discard both command outputs.
  if ! helm upgrade "${upgrade[@]}" --dry-run=server >/dev/null 2>&1; then
    printf '%s\n' 'monitoring_helm_dry_run=FAIL' >&2
    return 1
  fi
  local -a crds=(apply --server-side --field-manager=personal-server-monitoring-crds -f "$workdir/crds.yaml")
  if ! sudo -n k3s kubectl "${crds[@]}" --dry-run=server >"$workdir/crd-check" 2>&1; then
    # The source chart owns the old CRD schemas. Only transfer its reviewed fields.
    if ! awk '
      /^Apply failed with [0-9]+ conflicts?: conflicts? with "helm" using apiextensions.k8s.io\/v1:$/ { conflict=1; next }
      /^- \.metadata\.annotations\.(controller-gen\.kubebuilder\.io\/version|operator\.prometheus\.io\/version)$/ { next }
      /^- \.spec\.versions$/ { next }
      /^You may|^Please review|^are the ways you can resolve this warning:$/ { next }
      /^See https:|^\* |^  |^customresourcedefinition\.apiextensions\.k8s\.io\// { next }
      NF { unexpected=1 }
      END { exit (!conflict || unexpected) }
    ' "$workdir/crd-check"; then
      cat "$workdir/crd-check" >&2
      return 1
    fi
    crds+=(--force-conflicts)
    sudo -n k3s kubectl "${crds[@]}" --dry-run=server >/dev/null || return 1
  fi
  sudo -n k3s kubectl "${crds[@]}" || return 1
  sudo -n k3s kubectl wait --for=condition=Established --timeout=90s -f "$workdir/crds.yaml" || return 1
  helm upgrade "${upgrade[@]}" >/dev/null
)

fail() {
  printf '%s\n' "monitoring_install=FAIL" >&2
  return 1
}

usage() {
  printf '%s\n' "usage: $0 --render | --render-upgrade | --apply | --upgrade (writes require explicit mode and operational approval)" >&2
  printf '%s\n' "monitoring_install=FAIL" >&2
}

main() {
  local mode="${1:-}"
  [ "$#" -eq 1 ] || { usage; return 2; }
  case "$mode" in
    --render|--render-upgrade)
      renderer_ready || { fail; return 1; }
      if [ "$mode" = --render-upgrade ]; then set -- --is-upgrade; else set --; fi
      if helm template "$RELEASE" "$CHART" --namespace "$NAMESPACE" --version "$VERSION" --values "$VALUES" --values "$RELEASE_VALUES" --post-renderer "$POST_RENDERER" "$@"; then
        printf '%s\n' "monitoring_install=PASS" >&2
        return 0
      fi
      fail
      return 1
      ;;
    --apply)
      renderer_ready || { fail; return 1; }
      local preflight_output namespace_lookup namespace_created=0
      if ! preflight_output=$("$PREFLIGHT_SCRIPT" 2>&1) || ! grep -Fqx 'monitoring_preflight=PASS' <<< "$preflight_output"; then
        fail
        return 1
      fi
      if namespace_lookup=$(sudo k3s kubectl get namespace "$NAMESPACE" 2>&1); then
        printf '%s\n' "monitoring namespace already exists; refusing to apply" >&2
        fail
        return 1
      elif ! grep -Fq "Error from server (NotFound): namespaces \"$NAMESPACE\" not found" <<< "$namespace_lookup"; then
        printf '%s\n' "unable to establish monitoring namespace absence" >&2
        fail
        return 1
      fi
      if ! sudo k3s kubectl create namespace "$NAMESPACE" >/dev/null; then
        fail
        return 1
      fi
      namespace_created=1
      if helm upgrade --install "$RELEASE" "$CHART" \
        --namespace "$NAMESPACE" --version "$VERSION" \
        --values "$VALUES" --values "$RELEASE_VALUES" --wait --timeout 10m --post-renderer "$POST_RENDERER"; then
        printf '%s\n' "monitoring_install=PASS"
        return 0
      fi
      helm uninstall "$RELEASE" --namespace "$NAMESPACE" --wait --timeout 5m >/dev/null 2>&1 || true
      if [ "$namespace_created" -eq 1 ]; then
        sudo k3s kubectl delete namespace "$NAMESPACE" --ignore-not-found --wait=true >/dev/null 2>&1 || true
      fi
      fail
      return 1
      ;;
    --upgrade)
      renderer_ready || { fail; return 1; }
      local upgrade_preflight
      if ! upgrade_preflight=$("$PREFLIGHT_SCRIPT" 2>&1) || ! grep -Fqx 'monitoring_preflight=PASS' <<< "$upgrade_preflight" || ! existing_release_ready; then
        fail
        return 1
      fi
      # A historical Helm rollback may predate the manual dashboard corrections.
      # Never uninstall/delete or auto-rollback an existing monitoring release.
      if upgrade_release; then
        printf '%s\n' "monitoring_install=PASS"
        return 0
      fi
      fail
      return 1
      ;;
    *)
      usage
      return 2
      ;;
  esac
}

main "$@"
