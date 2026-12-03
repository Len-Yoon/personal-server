#!/usr/bin/env bash
# Resolve the live executor volume without taking the service offline.
set -euo pipefail

if [[ $# != 2 || ! "$1" =~ ^[a-z0-9./_-]+@sha256:[a-f0-9]{64}$ || "$2" != /* ||
      "$2" == *[,[:cntrl:]]* || ! -d "$2" || -L "$2" ]]; then
  printf '%s\n' 'homeops_backup_launcher=FAIL invalid_configuration' >&2
  exit 2
fi

image=$1
credentials=$2
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)
volume=$(docker inspect --format '{{range .Mounts}}{{if and (eq .Destination "/data/homeops-executor") (eq .Type "volume")}}{{println .Name}}{{end}}{{end}}' homeops-executor)
if [[ ! "$volume" =~ ^[A-Za-z0-9_.-]+$ ]]; then
  printf '%s\n' 'homeops_backup_launcher=FAIL restart_volume_unavailable' >&2
  exit 1
fi
docker volume inspect "$volume" >/dev/null
cd "$repo"
exec docker run --rm --pull=never --name personal-server-homeops-ledger-backup-run \
  --user 10001:10001 --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 768m --tmpfs /tmp:rw,nosuid,nodev,size=512m \
  --mount "type=volume,source=$volume,target=/source,readonly,volume-nocopy" \
  --mount "type=bind,source=$credentials,target=/run/secrets/homeops-backup,readonly" \
  --mount "type=bind,source=$repo/infra/k8s/tools/homeops-ledger-backup.py,target=/opt/homeops-ledger-backup.py,readonly" \
  --entrypoint python3 "$image" -B /opt/homeops-ledger-backup.py backup
