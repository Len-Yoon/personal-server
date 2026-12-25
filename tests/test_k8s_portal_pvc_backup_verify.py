import json
import os
import signal
import shlex
import fcntl
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from datetime import datetime, timedelta, timezone


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "infra/k8s/tools/portal-pvc-backup-verify.sh"


def safe_backup_stdout(output):
    """Expose only fixed public statuses in this test's assertion failure."""
    stages = {"writer_pause", "pvc_snapshot", "remote_upload", "remote_restore", "restore_validation",
              "writer-observation", "remote_preflight", "remote-credentials", "remote-timeout",
              "remote-config-password", "remote-path", "remote-auth", "remote-network", "remote-access",
              "lock", "portal_readiness", "portal-rollout-timeout", "portal-rollout-command",
              "portal_health", "evidence", "retention", "retention-cleanup", "reporting"}
    allowed = {"portal_pvc_backup_stage=" + stage for stage in stages}
    allowed.update({"pvc_backup_retention=PASS", "pvc_backup_retention=FAIL",
                    "portal_pvc_backup=PASS", "portal_pvc_backup=FAIL",
                    "backup_upload=UPLOADED", "backup_upload=SKIPPED_UNCHANGED"})
    return " | ".join(line for line in output.splitlines() if line in allowed)


class PortalPvcBackupVerifyTests(unittest.TestCase):
    def run_tool(self, mode="--go", *, runtime="k3s", runtime_marker_present=True, fail_at="", remote_error="", remote_timeout_attempts=0, rclone_timeout=None, rclone_retry_count=None, rclone_retry_backoff=None, missing_pvc=False, repeat=False, second_runtime=None, second_evidence_remaining=None, second_evidence_age=None, second_fail_at=None, refresh_window=None, max_age=None, namespace=None, existing_evidence="", special_entry=False, send_signal=False, followup_signal=False, lock_busy=False, require_urllib=False, health_status=200, rclone_config_file="", rclone_password_command="", readiness_timeout=None, assert_lock_fd_closed=False, hang_stream=False, signal_when="reader", assert_stream_child_stopped=False, execution_mode="host", command_timeout=None, writer_termination_timeout=None, rclone_config_work_dir="", pod_list_kind="PodList"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bin_dir = root / "bin"
            files = root / "pvc-files"
            state = root / "pvc-state"
            remote = root / "remote"
            evidence = root / "evidence" / "portal.evidence"
            calls = root / "calls.log"
            manifest = root / "reader-manifest.yaml"
            available_replicas = root / "portal-available-replicas"
            for path in (bin_dir, files, state, remote):
                path.mkdir(parents=True)
            evidence.parent.mkdir(parents=True)
            (files / "note.txt").write_text("same\n", encoding="utf-8")
            (state / "homeops.sqlite3").write_text("fake sqlite\n", encoding="utf-8")
            (root / "recipient.txt").write_text("recipient\n", encoding="utf-8")
            (root / "identity.txt").write_text("identity\n", encoding="utf-8")
            available_replicas.write_text("1\n", encoding="utf-8")
            marker = root / "runtime.mode"
            if runtime_marker_present:
                marker.write_text(runtime + "\n", encoding="utf-8")
            if existing_evidence:
                evidence.write_text(existing_evidence, encoding="utf-8")
            self.write_fakes(bin_dir, root, calls, manifest, files, state, remote)
            kubectl = bin_dir / "kubectl"
            kubectl.write_text(
                f'''#!/bin/sh
set -eu
printf '%s\\n' "kubectl $*" >> '{calls}'
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = scale ]; then
  case "$*" in *'scale deployment/portal-web --replicas=0'*) exit 42 ;; esac
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = availability-command ]; then
  case "$*" in *'get deployment portal-web -o jsonpath={{.status.availableReplicas}}'*) exit 42 ;; esac
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = availability-timeout ]; then
  case "$*" in *'get deployment portal-web -o jsonpath={{.status.availableReplicas}}'*) exit 124 ;; esac
fi
if [ "${{PORTAL_FAKE_MISSING_PVC:-}}" = 1 ]; then
  case "$*" in *'get pvc/'*) exit 42 ;; esac
fi
case "$*" in
  *'get pods -l app.kubernetes.io/name=portal-web -o json')
    if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = pod-list-permission ]; then exit 42; fi
    if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = pod-list-malformed-items ]; then printf '%s\\n' '{{"kind":"List","items":{{}}}}'; exit 0; fi
    if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = pod-list-malformed-metadata ]; then printf '%s\\n' '{{"kind":"List","items":[{{"metadata":{{"name":""}}}}]}}'; exit 0; fi
    if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = pod-list-after-pause ] && [ "$(cat "${{PORTAL_FAKE_AVAILABLE_REPLICAS_FILE}}")" = 0 ]; then exit 42; fi
    if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = terminating-writer ] || [ "$(cat "${{PORTAL_FAKE_AVAILABLE_REPLICAS_FILE}}")" = 1 ]; then
      printf '{{"kind":"%s","items":[{{"metadata":{{"name":"portal-web-1","deletionTimestamp":"synthetic"}}}}]}}\\n' "$PORTAL_FAKE_POD_LIST_KIND"
    else printf '{{"kind":"%s","items":[]}}\\n' "$PORTAL_FAKE_POD_LIST_KIND"; fi
    exit 0 ;;
  *'get deployment portal-web -o jsonpath={{.spec.replicas}}') printf '%s\\n' '1'; exit 0 ;;
  *'get pvc/portal-web-files-dynamic -o jsonpath={{.status.phase}}') printf '%s\\n' 'Bound'; exit 0 ;;
  *'get pvc/portal-web-state-dynamic -o jsonpath={{.status.phase}}') printf '%s\\n' 'Bound'; exit 0 ;;
  *'get deployment portal-web -o jsonpath={{.status.availableReplicas}}') cat "${{PORTAL_FAKE_AVAILABLE_REPLICAS_FILE}}"; exit 0 ;;
  *'scale deployment/portal-web --replicas=0') printf '%s\\n' '0' > "${{PORTAL_FAKE_AVAILABLE_REPLICAS_FILE}}"; exit 0 ;;
  *'scale deployment/portal-web --replicas=1') printf '%s\\n' '1' > "${{PORTAL_FAKE_AVAILABLE_REPLICAS_FILE}}"; exit 0 ;;
  *'get nodes --no-headers') printf '%s\\n' 'node-1 Ready'; exit 0 ;;
esac
exit 0
''',
                encoding="utf-8",
            )
            kubectl.chmod(0o755)
            env = {
                **os.environ,
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "PORTAL_NAMESPACE": "personal-server",
                "PORTAL_RUNTIME_MARKER": str(marker),
                "PORTAL_BACKUP_EVIDENCE": str(evidence),
                "PORTAL_BACKUP_STATE_DIR": str(root / "backup-state"),
                "PORTAL_AGE_RECIPIENT": str(root / "recipient.txt"),
                "PORTAL_AGE_IDENTITY": str(root / "identity.txt"),
                "PORTAL_BACKUP_REMOTE": f"fake:{remote}",
                "PORTAL_FAKE_FAIL_AT": fail_at,
                "PORTAL_FAKE_POD_LIST_KIND": pod_list_kind,
                "PORTAL_FAKE_REMOTE_ERROR": remote_error,
                "PORTAL_FAKE_REMOTE_TIMEOUT_ATTEMPTS": str(remote_timeout_attempts),
                "PORTAL_FAKE_REMOTE_LSD_COUNT_FILE": str(root / "remote-lsd-count"),
                "PORTAL_FAKE_MISSING_PVC": "1" if missing_pvc else "",
                "PORTAL_FAKE_SPECIAL_ENTRY": "1" if special_entry else "",
                "PORTAL_FAKE_HOLD": "1" if send_signal and signal_when == "reader" else "",
                "PORTAL_FAKE_READER_WAIT": str(root / "reader-wait"),
                "PORTAL_FAKE_HANG_STREAM": "1" if hang_stream else "",
                "PORTAL_FAKE_STREAM_WAIT": str(root / "stream-wait"),
                "PORTAL_FAKE_STREAM_CHILD_PID": str(root / "stream-child.pid"),
                "PORTAL_FAKE_CLEANUP_DELETE_WAIT": str(root / "cleanup-delete-wait"),
                "PORTAL_FAKE_HOLD_CLEANUP_DELETE": "1" if followup_signal else "",
                "PORTAL_FAKE_NOISY": "1",
                "PORTAL_FAKE_LOCK_BUSY": "1" if lock_busy else "",
                "PORTAL_FAKE_REQUIRE_URLLIB": "1" if require_urllib else "",
                "PORTAL_FAKE_HEALTH_STATUS": str(health_status),
                "PORTAL_FAKE_AVAILABLE_REPLICAS_FILE": str(available_replicas),
                "PORTAL_RCLONE_CONFIG_FILE": rclone_config_file,
                "PORTAL_RCLONE_CONFIG_WORK_DIR": rclone_config_work_dir,
                "PORTAL_FAKE_HOLD_TRANSFER": "1" if send_signal and signal_when == "upload" else "",
                "PORTAL_FAKE_TRANSFER_WAIT": str(root / "transfer-wait"),
                "PORTAL_RCLONE_PASSWORD_COMMAND": rclone_password_command,
                "PORTAL_FAKE_ASSERT_LOCK_FD_CLOSED": "1" if assert_lock_fd_closed else "",
                "PORTAL_BACKUP_EXECUTION_MODE": execution_mode,
                "PORTAL_BACKUP_FILES_MOUNT": str(files) if execution_mode == "in-cluster" else "/data/files",
                "PORTAL_BACKUP_STATE_MOUNT": str(state) if execution_mode == "in-cluster" else "/data/portal-web-state",
            }
            if writer_termination_timeout is not None:
                env["PORTAL_WRITER_TERMINATION_TIMEOUT_SECONDS"] = str(writer_termination_timeout)
            if readiness_timeout is not None:
                env["PORTAL_READINESS_TIMEOUT_SECONDS"] = str(readiness_timeout)
            if max_age is not None:
                env["PORTAL_BACKUP_MAX_AGE_SECONDS"] = str(max_age)
            if refresh_window is not None:
                env["PORTAL_BACKUP_EVIDENCE_REFRESH_WINDOW_SECONDS"] = str(refresh_window)
            if rclone_timeout is not None:
                env["PORTAL_RCLONE_TIMEOUT_SECONDS"] = str(rclone_timeout)
            if rclone_retry_count is not None:
                env["PORTAL_RCLONE_PREFLIGHT_RETRY_COUNT"] = str(rclone_retry_count)
            if rclone_retry_backoff is not None:
                env["PORTAL_RCLONE_PREFLIGHT_RETRY_BACKOFF_SECONDS"] = str(rclone_retry_backoff)
            if namespace is not None:
                env["PORTAL_NAMESPACE"] = namespace
            if send_signal:
                process = subprocess.Popen(["bash", str(SCRIPT), mode], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    reader_wait = root / ("stream-wait" if signal_when == "stream" else "transfer-wait" if signal_when == "upload" else "reader-wait")
                    deadline = time.monotonic() + 30
                    while not reader_wait.exists() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(reader_wait.exists(), "signal boundary was not reached")
                    process.send_signal(signal.SIGTERM)
                    if followup_signal:
                        cleanup_delete_wait = root / "cleanup-delete-wait"
                        deadline = time.time() + 8
                        while not cleanup_delete_wait.exists() and time.time() < deadline:
                            time.sleep(0.01)
                        self.assertTrue(cleanup_delete_wait.exists(), "cleanup did not begin reader deletion")
                        process.send_signal(signal.SIGTERM)
                    stdout, stderr = process.communicate(timeout=10)
                    result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
                    if assert_stream_child_stopped:
                        child_pid_file = root / "stream-child.pid"
                        self.assertTrue(child_pid_file.exists(), "fake stream child did not start")
                        child_pid = int(child_pid_file.read_text(encoding="utf-8"))
                        deadline = time.time() + 2
                        while self.process_is_live(child_pid) and time.time() < deadline:
                            time.sleep(0.01)
                        self.assertFalse(self.process_is_live(child_pid), "interrupted stream child survived")
                        lock_path = root / "backup-state/portal-pvc-backup.lock"
                        with lock_path.open("rb") as lock_stream:
                            fcntl.flock(lock_stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            fcntl.flock(lock_stream, fcntl.LOCK_UN)
                finally:
                    # A failed signal-boundary assertion must not leave a child
                    # using a fake directory that TemporaryDirectory removes.
                    if process.poll() is None:
                        process.send_signal(signal.SIGTERM)
                        try:
                            process.communicate(timeout=15)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.communicate(timeout=5)
            else:
                result = subprocess.run(
                    ["bash", str(SCRIPT), mode],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=command_timeout,
                )
            if repeat:
                self.assertEqual(result.returncode, 0, result.stderr)
                if second_evidence_remaining is not None or second_evidence_age is not None:
                    values = dict(line.split("=", 1) for line in evidence.read_text(encoding="utf-8").splitlines())
                    now = datetime.now(timezone.utc)
                    if second_evidence_remaining is not None:
                        values["evidence_expires_at"] = (now + timedelta(seconds=second_evidence_remaining)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    if second_evidence_age is not None:
                        for key in ("backup_completed_at", "restore_verified_at"):
                            values[key] = (now - timedelta(seconds=second_evidence_age)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    evidence.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
                if second_fail_at is not None:
                    env["PORTAL_FAKE_FAIL_AT"] = second_fail_at
                if second_runtime is not None and evidence.exists():
                    evidence.write_text(
                        evidence.read_text(encoding="utf-8").replace(
                            "source_runtime=k3s-pvc", f"source_runtime={second_runtime}"
                        ),
                        encoding="utf-8",
                    )
                result = subprocess.run(
                    ["bash", str(SCRIPT), mode],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=command_timeout,
                )
            recorded_calls = calls.read_text(encoding="utf-8") if calls.exists() else ""
            recorded_manifest = manifest.read_text(encoding="utf-8") if manifest.exists() else ""
            recorded_evidence = evidence.read_text(encoding="utf-8") if evidence.exists() else ""
            return result, recorded_calls, recorded_manifest, recorded_evidence

    @staticmethod
    def process_is_live(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def test_new_verified_backup_runs_retention_after_writer_restoration(self):
        result, calls, _, proof = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("rclone lsjson", calls)
        self.assertLess(calls.index("scale deployment/portal-web --replicas=1"), calls.index("rclone lsjson"))
        self.assertIn("pvc_backup_retention=PASS", result.stdout)

    def test_retention_failure_preserves_successful_backup_proof(self):
        result, calls, _, proof = self.run_tool(fail_at="retention")
        self.assertEqual(result.returncode, 1)
        self.assertIn("backup_status=success", proof)
        self.assertIn("restore_status=success", proof)
        self.assertIn("pvc_backup_retention=FAIL", result.stdout)
        self.assertIn("portal_pvc_backup_stage=retention", result.stdout)
        self.assertNotIn("deletefile", calls)

    @staticmethod
    def write_fakes(bin_dir, root, calls, manifest, files, state, remote):
        def write(name, text):
            path = bin_dir / name
            path.write_text(text, encoding="utf-8")
            path.chmod(0o755)

        # WSL can resync its clock backwards between shell date and Python
        # validation. Give the fake backup and remote inventory one past instant.
        # Keep the validators on real UTC, including future-evidence rejection.
        snapshot = (datetime.now(timezone.utc) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if os.uname().sysname == "Linux":
            write("date", f"""#!/bin/sh
set -eu
case "$*" in
  "-u -d "*) exec /bin/date -u -d "{snapshot} $3" "$4" ;;
  "-u +"*) exec /bin/date -u -d "{snapshot}" "$2" ;;
  *) exec /bin/date "$@" ;;
esac
""")

        write(
            "sudo",
            f"#!/bin/sh\nprintf '%s\\n' \"sudo $*\" >> '{calls}'\nif [ \"${{1:-}}\" = -n ]; then shift; fi\nif [ \"${{1:-}}\" = -v ]; then exit 0; fi\nexec \"$@\"\n",
        )
        write("flock", "#!/usr/bin/env python3\nimport os,sys,fcntl\nif os.environ.get('PORTAL_FAKE_LOCK_BUSY')=='1':sys.exit(1)\nfcntl.flock(int(sys.argv[-1]),fcntl.LOCK_EX|fcntl.LOCK_NB)\n")
        write(
            "k3s",
            f'''#!/bin/sh
set -eu
printf '%s\\n' "k3s $*" >> '{calls}'
shift
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = reader ]; then
  case "$*" in *'wait --for=condition=Ready'*) exit 42 ;; esac
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = availability-command ]; then
  case "$*" in *'get deployment portal-web -o jsonpath={{.status.availableReplicas}}'*) exit 42 ;; esac
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = availability-timeout ]; then
  case "$*" in *'get deployment portal-web -o jsonpath={{.status.availableReplicas}}'*) exit 124 ;; esac
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = health ]; then
  case "$*" in *'exec portal-web-1'*) exit 42 ;; esac
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = stream ]; then
  case "$*" in *'exec -i'*) exit 42 ;; esac
fi
if [ "${{PORTAL_FAKE_ASSERT_LOCK_FD_CLOSED:-}}" = 1 ]; then
  case "$*" in
    *'exec -i'*)
      if (: >&9) 2>/dev/null; then exit 42; fi
      ;;
  esac
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = scale ]; then
  case "$*" in *'scale deployment/portal-web --replicas=0'*) exit 42 ;; esac
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = restore ]; then
  case "$*" in *'scale deployment/portal-web --replicas=1'*) exit 42 ;; esac
fi
if [ "${{PORTAL_FAKE_MISSING_PVC:-}}" = 1 ]; then
  case "$*" in *'get pvc/'*) exit 42 ;; esac
fi
case "$*" in
  'get nodes --no-headers') printf '%s\\n' 'node-1 Ready'; exit 0 ;;
  *'get deployment portal-web -o jsonpath={{.status.availableReplicas}}')
    cat "${{PORTAL_FAKE_AVAILABLE_REPLICAS_FILE}}"; exit 0 ;;
  *'get deployment portal-web -o jsonpath={{.spec.replicas}}') printf '%s\\n' '1'; exit 0 ;;
  *'get pvc/portal-web-files-dynamic -o jsonpath={{.status.phase}}') printf '%s\\n' 'Bound'; exit 0 ;;
  *'get pvc/portal-web-state-dynamic -o jsonpath={{.status.phase}}') printf '%s\\n' 'Bound'; exit 0 ;;
  *'scale deployment/portal-web --replicas=0') printf '%s\\n' '0' > "${{PORTAL_FAKE_AVAILABLE_REPLICAS_FILE}}"; exit 0 ;;
  *'scale deployment/portal-web --replicas=1') printf '%s\\n' '1' > "${{PORTAL_FAKE_AVAILABLE_REPLICAS_FILE}}"; exit 0 ;;
  *'wait --for=delete pod'*) exit 0 ;;
  *'wait --for=condition=Ready pod/'*)
    touch "${{PORTAL_FAKE_READER_WAIT}}"
    if [ "${{PORTAL_FAKE_HOLD:-}}" = 1 ]; then sleep 5; fi
    exit 0 ;;
  *'create -f -')
    cat > '{manifest}'
    if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = create ] && grep -Fq 'kind: Pod' '{manifest}'; then exit 42; fi
    exit 0 ;;
  *'get pod -l app.kubernetes.io/name=portal-web'*) printf '%s\\n' portal-web-1; exit 0 ;;
  *'exec portal-web-1'*)
    case "$*" in
      *'import urllib.request; response = urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=10); raise SystemExit(0 if response.status == 200 else 1)')
        [ "${{PORTAL_FAKE_HEALTH_STATUS:-200}}" = 200 ] && exit 0 || exit 42 ;;
      *python3*) exit 42 ;;
    esac
    exit 42 ;;
  *'delete pod'*)
    if [ "${{PORTAL_FAKE_HOLD_CLEANUP_DELETE:-}}" = 1 ]; then
      touch "${{PORTAL_FAKE_CLEANUP_DELETE_WAIT}}"
      sleep 1
    fi
    exit 0 ;;
  *'exec -i'*'/data/files'*)
    if [ "${{PORTAL_FAKE_HANG_STREAM:-}}" = 1 ]; then
      sleep 60 &
      echo "$!" > "${{PORTAL_FAKE_STREAM_CHILD_PID}}"
      touch "${{PORTAL_FAKE_STREAM_WAIT}}"
      wait "$!"
      exit 0
    fi
    if [ "${{PORTAL_FAKE_SPECIAL_ENTRY:-}}" = 1 ]; then exit 42; fi
    tar -C '{files}' -cf - .; exit 0 ;;
  *'exec -i'*'/data/portal-web-state'*) tar -C '{state}' -cf - .; exit 0 ;;
esac
exit 0
''',
        )
        write(
            "age",
            '''#!/bin/sh
set -eu
output=''; input=''
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o|-i) output=$2; shift 2 ;;
    -R) shift 2 ;;
    -d) shift ;;
    *) input=$1; shift ;;
  esac
done
cp "$input" "$output"
''',
        )
        write(
            "rclone",
            f'''#!/bin/sh
set -eu
printf '%s\\n' "rclone $*" >> '{calls}'
while [ "$#" -gt 0 ]; do
  case "$1" in
    --config|--password-command|--log-level) shift 2 ;;
    --immutable) shift ;;
    *) break ;;
  esac
done
operation=$1
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = remote ] && [ "$operation" = lsd ]; then
  printf '%s\\n' "${{PORTAL_FAKE_REMOTE_ERROR:-fake-remote-secret /private/noisy/path}}" >&2
  exit 42
fi
if [ "$operation" = lsd ]; then
  count=0
  if [ -f "${{PORTAL_FAKE_REMOTE_LSD_COUNT_FILE}}" ]; then
    count=$(cat "${{PORTAL_FAKE_REMOTE_LSD_COUNT_FILE}}")
  fi
  count=$((count + 1))
  printf '%s\\n' "$count" > "${{PORTAL_FAKE_REMOTE_LSD_COUNT_FILE}}"
  if [ "$count" -le "${{PORTAL_FAKE_REMOTE_TIMEOUT_ATTEMPTS:-0}}" ]; then
    exit 124
  fi
fi
if [ "${{PORTAL_FAKE_ASSERT_LOCK_FD_CLOSED:-}}" = 1 ] && [ "$operation" = copyto ]; then
  fd_mode=$(python3 -c 'import fcntl, os; print(fcntl.fcntl(9, fcntl.F_GETFL) & os.O_ACCMODE)' 2>/dev/null) || exit 42
  [ "$fd_mode" = 0 ] || exit 42
fi
if [ "$operation" = lsjson ]; then
  [ "${{PORTAL_FAKE_FAIL_AT:-}}" != retention ] || exit 42
  python3 - '{remote}' <<'INVENTORY'
import json, sys
from pathlib import Path
print(json.dumps([dict(Name=p.name, Path=p.name, ID=p.name, Size=p.stat().st_size,
                      IsDir=False, ModTime='{snapshot}')
                  for p in Path(sys.argv[1]).rglob('portal-*.tar.age')]))
INVENTORY
  exit 0
fi
if [ "$operation" = lsd ]; then exit 0; fi
if [ "${{PORTAL_FAKE_HOLD_TRANSFER:-}}" = 1 ] && [ "$operation" = copyto ]; then
  printf '%s\\n' "$$" > "${{PORTAL_FAKE_STREAM_CHILD_PID}}"
  touch "${{PORTAL_FAKE_TRANSFER_WAIT}}"
  exec sleep 60
fi
if [ "${{PORTAL_FAKE_FAIL_AT:-}}" = upload ] && [ "$operation" = copyto ]; then
  printf '%s\\n' 'fake-upload-secret /private/noisy/path' >&2
  exit 42
fi
shift
while [ "$#" -gt 0 ]; do
  case "$1" in
    --log-level) shift 2 ;;
    --immutable) shift ;;
    *) break ;;
  esac
done
src=$1; dst=$2
case "$src" in fake:*) src='{remote}/'"${{src#fake:}}";; esac
case "$dst" in fake:*) dst='{remote}/'"${{dst#fake:}}";; esac
mkdir -p "$(dirname "$dst")"
cp "$src" "$dst"
''',
        )
        write(
            "sqlite3",
            '''#!/bin/sh
set -eu
db=$1; query=$2
case "$query" in
  *'PRAGMA quick_check'*) printf '%s\\n' ok ;;
  *'.backup '*) destination=$(printf '%s' "$query" | sed -n "s/.*backup '\\(.*\\)'/\\1/p"); cp "$db" "$destination" ;;
esac
''',
        )

    def test_check_mode_never_scales_or_creates_reader_pod(self):
        result, calls, _, _ = self.run_tool("--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("portal_pvc_backup=PASS", result.stdout)
        self.assertNotIn("scale deployment/portal-web", calls)
        self.assertNotIn("create -f", calls)

    def test_in_cluster_mode_uses_kubectl_without_sudo_or_k3s(self):
        result, calls, _, _ = self.run_tool("--check", execution_mode="in-cluster")
        self.assertEqual(result.returncode, 0, result.stderr + " calls=" + calls)
        self.assertNotIn("sudo -n k3s", calls)
        self.assertNotIn("get nodes", calls)
        self.assertIn("kubectl -n personal-server", calls)

    def test_in_cluster_mode_reads_and_patches_nonsecret_evidence_without_host_marker(self):
        """Removing the host marker check must not bypass fixed evidence persistence."""
        result, calls, _, _ = self.run_tool(
            "--go", execution_mode="in-cluster", runtime_marker_present=False
        )

        self.assertEqual(result.returncode, 0, result.stderr + " calls=" + calls)
        self.assertIn(
            "get configmap portal-pvc-backup-evidence -o jsonpath={.data.evidence}", calls
        )
        self.assertIn("patch configmap portal-pvc-backup-evidence", calls)
        self.assertNotIn("secret", calls.lower())

    def test_in_cluster_failure_reports_only_allowlisted_status_after_portal_restore(self):
        """A failed upload must be reported only after restoring Portal and with relay-safe keys."""
        result, calls, _, _ = self.run_tool(
            "--go", execution_mode="in-cluster", fail_at="upload", runtime_marker_present=False
        )

        self.assertNotEqual(result.returncode, 0)
        restore = "scale deployment/portal-web --replicas=1"
        status_line = next(
            line for line in calls.splitlines() if "patch configmap sre-telegram-backup-status" in line
        )
        self.assertLess(calls.index(restore), calls.index(status_line))
        patch = json.loads(status_line.split("--patch ", 1)[1])
        self.assertEqual(
            {operation["path"] for operation in patch},
            {"/data/run_id", "/data/status", "/data/completed_at", "/data/stage"},
        )
        self.assertTrue(all(operation["op"] == "add" for operation in patch))
        self.assertIn('"value":"failed"', status_line)
        self.assertNotIn("apply -f", calls)
        self.assertNotIn("create -f", calls)
        self.assertNotIn(" exec ", calls)

    def test_in_cluster_availability_command_failure_reports_restore_failed_after_portal_restore(self):
        result, calls, _, _ = self.run_tool(
            "--go", execution_mode="in-cluster", fail_at="availability-command"
        )

        self.assertNotEqual(result.returncode, 0)
        restore = "scale deployment/portal-web --replicas=1"
        status_line = next(
            line for line in calls.splitlines() if "patch configmap sre-telegram-backup-status" in line
        )
        self.assertLess(calls.index(restore), calls.index(status_line))
        self.assertIn('"value":"restore_failed"', status_line)
        self.assertIn('"value":"portal-rollout-command"', status_line)
        self.assertNotIn("error:", status_line)

    def test_in_cluster_mode_waits_for_zero_available_writers_before_snapshot(self):
        result, calls, _, _ = self.run_tool("--go", execution_mode="in-cluster")
        self.assertEqual(result.returncode, 0, result.stderr + " calls=" + calls)
        wait_call = "get deployment portal-web -o jsonpath={.status.availableReplicas}"
        self.assertIn(wait_call, calls)
        self.assertLess(calls.index("kubectl -n personal-server scale deployment/portal-web --replicas=0"), calls.index(wait_call))
        report_line = next(line for line in calls.splitlines()
                           if "patch configmap sre-telegram-backup-status" in line and "/data/retention_summary" in line)
        operations = json.loads(report_line.split("--patch ", 1)[1])
        summary = json.loads(next(op["value"] for op in operations if op["path"] == "/data/retention_summary"))
        self.assertEqual(set(summary), {"schema_version", "status", "finished_at", "kept_count", "deleted_count", "reclaimed_bytes", "reason"})
        self.assertEqual(summary["status"], "success")
        self.assertEqual(summary["deleted_count"], 0)
        self.assertEqual(summary["reclaimed_bytes"], 0)
        self.assertGreaterEqual(summary["kept_count"], 1)

    def test_in_cluster_terminating_writer_blocks_snapshot_even_when_available_is_zero(self):
        result, calls, _, _ = self.run_tool('--go', execution_mode='in-cluster',
                                          fail_at='terminating-writer', writer_termination_timeout=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('scale deployment/portal-web --replicas=0', calls)
        self.assertIn('scale deployment/portal-web --replicas=1', calls)
        self.assertNotIn('pvc_snapshot', result.stdout)
        self.assertNotIn('rclone copyto', calls)

    def test_invalid_writer_deadline_holds_before_pause(self):
        for value in ("0", "121", "01", "1x"):
            with self.subTest(value=value):
                result, calls, _, _ = self.run_tool(execution_mode="in-cluster", writer_termination_timeout=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("scale deployment/portal-web", calls)
                self.assertNotIn("pvc_snapshot", result.stdout)

    def test_in_cluster_pod_list_permission_failure_holds_before_writer_pause(self):
        result, calls, _, _ = self.run_tool('--go', execution_mode='in-cluster', fail_at='pod-list-permission')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('scale deployment/portal-web --replicas=0', calls)
        self.assertNotIn('pvc_snapshot', result.stdout)

    def test_in_cluster_pod_list_failure_after_pause_restores_writer_without_snapshot(self):
        result, calls, _, _ = self.run_tool('--go', execution_mode='in-cluster', fail_at='pod-list-after-pause')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('scale deployment/portal-web --replicas=1', calls)
        self.assertNotIn('pvc_snapshot', result.stdout)

    def test_in_cluster_pod_list_is_checked_before_pause_and_empty_gate_after_pause(self):
        result, calls, _, _ = self.run_tool('--go', execution_mode='in-cluster')
        self.assertEqual(result.returncode, 0, result.stderr)
        query='get pods -l app.kubernetes.io/name=portal-web -o json'
        pause='scale deployment/portal-web --replicas=0'
        self.assertLess(calls.index(query), calls.index(pause))
        self.assertGreater(calls.rindex(query), calls.index(pause))
        self.assertIn('pvc_snapshot', result.stdout)

    def test_in_cluster_go_reads_own_mount_without_reader_pod_or_exec(self):
        result, calls, manifest, _ = self.run_tool("--go", execution_mode="in-cluster")
        self.assertEqual(result.returncode, 0, result.stderr + " calls=" + calls)
        self.assertIn("portal_pvc_backup=PASS", result.stdout)
        self.assertNotIn("create -f", calls)
        self.assertNotIn("delete pod", calls)
        self.assertNotIn(" exec ", calls)
        self.assertEqual(manifest, "")

    def test_in_cluster_failure_restores_original_portal_replica(self):
        result, calls, _, _ = self.run_tool("--go", execution_mode="in-cluster", fail_at="upload")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kubectl -n personal-server scale deployment/portal-web --replicas=0", calls)
        self.assertIn("kubectl -n personal-server scale deployment/portal-web --replicas=1", calls)
        self.assertNotIn("sudo", calls)
        self.assertNotIn("k3s", calls)

    def test_in_cluster_scale_failure_restores_original_portal_replica(self):
        result, calls, _, _ = self.run_tool("--go", execution_mode="in-cluster", fail_at="scale")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kubectl -n personal-server scale deployment/portal-web --replicas=0", calls)
        self.assertIn("kubectl -n personal-server scale deployment/portal-web --replicas=1", calls)
        self.assertNotIn("k3s", calls)

    def test_in_cluster_missing_pvc_blocks_before_writer_pause(self):
        result, calls, _, _ = self.run_tool("--go", execution_mode="in-cluster", missing_pvc=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kubectl -n personal-server get pvc/portal-web-files-dynamic", calls)
        self.assertNotIn("scale deployment/portal-web --replicas=0", calls)

    def test_in_cluster_mode_uses_fixed_secret_and_work_defaults(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("/work/data/portal-runtime.mode", text)
        self.assertIn("/work/.portal-backup-verified", text)
        self.assertIn("/run/secrets/portal-backup/age-recipient", text)
        self.assertIn("/run/secrets/portal-backup/age-identity", text)

    def test_restore_and_portal_recovery_failures_set_restore_specific_stages(self):
        text = SCRIPT.read_text(encoding="utf-8")
        restore = text[text.index("progress remote_restore") : text.index("ARTIFACT_DIGEST=")]
        cleanup_start = text.index("if [ \"$WRITERS_SCALED\" -eq 1")
        cleanup = text[cleanup_start : text.index("WRITERS_SCALED=0", cleanup_start)]
        self.assertIn("FAILURE_STAGE='remote_restore'", restore)
        self.assertIn("FAILURE_STAGE='restore_validation'", restore)
        self.assertIn("FAILURE_STAGE='portal_readiness'", cleanup)

    def test_kubernetes_commands_use_the_limited_noninteractive_k3s_sudo_grant(self):
        """Automatic backups may only use the existing passwordless k3s sudo grant."""
        text = SCRIPT.read_text(encoding="utf-8")

        self.assertIn("sudo -n k3s kubectl", text)
        self.assertNotIn("sudo -n true", text)
        self.assertNotIn("sudo -v", text)
        self.assertLess(text.index("ensure_sudo_access || exit 1"), text.index("assert_preflight || exit 1"))

    def test_credential_paths_are_passed_to_rclone_without_a_password_environment_variable(self):
        """The systemd credential boundary must reach rclone without exposing a secret."""
        text = SCRIPT.read_text(encoding="utf-8")
        remote_preflight = text[text.index("assert_remote_access() {") : text.index("acquire_lock() {")]

        self.assertIn("PORTAL_RCLONE_CONFIG_FILE", text)
        self.assertIn("PORTAL_RCLONE_PASSWORD_COMMAND", text)
        self.assertIn("--password-command", text)
        self.assertNotIn("RCLONE_CONFIG_PASS", text)
        self.assertIn("--config", text)

    def test_remote_preflight_passes_credential_file_paths_without_echoing_a_password(self):
        with tempfile.TemporaryDirectory() as directory:
            credential_dir = Path(directory)
            config_file = credential_dir / "rclone-config"
            password_file = credential_dir / "rclone-config-passphrase"
            config_file.write_text("encrypted-config", encoding="utf-8")
            password_file.write_text("passphrase", encoding="utf-8")
            result, calls, _, _ = self.run_tool_with_rclone_credentials(config_file, password_file, "--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("portal_pvc_backup=PASS", result.stdout)
        self.assertIn(f"--config {config_file}", calls)
        self.assertIn(f"--password-command /usr/bin/cat {password_file}", calls)
        self.assertNotIn("passphrase", result.stdout + result.stderr)

    def test_go_passes_credential_file_paths_for_upload_and_remote_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            credential_dir = Path(directory)
            config_file = credential_dir / "rclone-config"
            password_file = credential_dir / "rclone-config-passphrase"
            config_file.write_text("encrypted-config", encoding="utf-8")
            password_file.write_text("passphrase", encoding="utf-8")
            result, calls, _, _ = self.run_tool_with_rclone_credentials(config_file, password_file, "--go")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count(" copyto"), 2)
        self.assertEqual(calls.count(f"--config {config_file}"), 4)
        self.assertEqual(calls.count(f"--password-command /usr/bin/cat {password_file}"), 4)
        self.assertNotIn("passphrase", result.stdout + result.stderr)

    def run_tool_with_rclone_credentials(self, config_file, password_file, mode):
        return self.run_tool(
            mode,
            rclone_config_file=str(config_file),
            rclone_password_command=f"/usr/bin/cat {password_file}",
        )

    def test_remote_preflight_uses_rclone_password_command_boundary_and_has_deadline(self):
        """The automated path must receive only a credential command and deadline."""
        text = SCRIPT.read_text(encoding="utf-8")
        remote_preflight = text[text.index("assert_remote_access() {") : text.index("acquire_lock() {")]

        self.assertIn(
            'RCLONE_PREFLIGHT_TIMEOUT_SECONDS=${PORTAL_RCLONE_TIMEOUT_SECONDS:-30}', text
        )
        self.assertIn(
            'RCLONE_PREFLIGHT_RETRY_COUNT=${PORTAL_RCLONE_PREFLIGHT_RETRY_COUNT:-1}', text
        )
        self.assertIn(
            'RCLONE_PREFLIGHT_RETRY_BACKOFF_SECONDS=${PORTAL_RCLONE_PREFLIGHT_RETRY_BACKOFF_SECONDS:-5}', text
        )
        self.assertIn(
            'rclone_with_credentials_timeout "$RCLONE_PREFLIGHT_TIMEOUT_SECONDS"',
            remote_preflight,
        )
        self.assertNotIn("RCLONE_CONFIG_PASS", remote_preflight)

    def test_check_mode_rejects_non_k3s_runtime_without_mutation(self):
        result, calls, _, _ = self.run_tool("--check", runtime="compose")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup=FAIL", result.stdout)
        self.assertNotIn("scale deployment/portal-web", calls)
        self.assertNotIn("create -f", calls)

    def test_check_mode_rejects_missing_pvc_without_scaling(self):
        result, calls, _, _ = self.run_tool("--check", missing_pvc=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup=FAIL", result.stdout)
        self.assertNotIn("scale deployment/portal-web", calls)

    def test_check_mode_preserves_existing_evidence_on_success_and_failure(self):
        previous = "existing-evidence\n"
        result, _, _, evidence = self.run_tool("--check", existing_evidence=previous)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(evidence, previous)
        result, _, _, evidence = self.run_tool("--check", runtime="compose", existing_evidence=previous)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(evidence, previous)

    def test_namespace_override_is_rejected_before_kubernetes_reads(self):
        result, calls, _, _ = self.run_tool("--check", namespace="other")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("get nodes", calls)

    def test_scale_failure_still_attempts_original_replica_restore(self):
        result, calls, _, _ = self.run_tool("--go", fail_at="scale")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scale deployment/portal-web --replicas=0", calls)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)

    def test_restore_failure_cannot_report_pass(self):
        result, calls, _, _ = self.run_tool("--go", fail_at="restore")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "\n".join((
            "portal_pvc_backup_stage=writer_pause",
            "portal_pvc_backup_stage=pvc_snapshot",
            "portal_pvc_backup_stage=remote_upload",
            "portal_pvc_backup_stage=remote_restore",
            "portal_pvc_backup_stage=restore_validation",
            "portal_pvc_backup_stage=portal_readiness",
            "portal_pvc_backup=FAIL",
        )))
        self.assertIn("kubectl -n personal-server delete pod", calls)

    def test_signal_forces_fail_after_cleanup(self):
        result, calls, _, _ = self.run_tool("--go", send_signal=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("portal_pvc_backup=PASS", result.stdout)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)

    def test_followup_signal_during_cleanup_still_deletes_reader_and_restores_portal(self):
        result, calls, _, _ = self.run_tool("--go", send_signal=True, followup_signal=True)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kubectl -n personal-server delete pod", calls)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)

    def test_cleanup_ignores_followup_termination_signals_until_portal_is_restored(self):
        text = SCRIPT.read_text(encoding="utf-8")
        cleanup = text[text.index("cleanup() {") : text.index('case "${1:-}" in')]

        self.assertIn("trap '' INT TERM HUP", cleanup)
        self.assertNotIn("trap - EXIT INT TERM HUP", cleanup)

    def test_create_failure_still_deletes_the_reserved_reader_name(self):
        result, calls, _, _ = self.run_tool("--go", fail_at="create")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("create -f -", calls)
        self.assertIn("kubectl -n personal-server delete pod", calls)

    def test_special_entry_in_staged_pvc_tree_is_rejected_before_upload(self):
        result, calls, _, _ = self.run_tool("--go", special_entry=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("rclone copyto", calls)

    def test_go_success_writes_k3s_pvc_evidence_after_restore(self):
        result, calls, _, evidence = self.run_tool("--go", require_urllib=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("portal_pvc_backup=PASS", result.stdout)
        self.assertIn("source_runtime=k3s-pvc", evidence)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)
        self.assertIn("get deployment portal-web -o jsonpath={.status.availableReplicas}", calls)
        self.assertIn("exec portal-web-1", calls)

    def test_portal_readiness_wait_defaults_to_five_minutes_and_can_be_overridden(self):
        result, default_calls, _, _ = self.run_tool("--go")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("get deployment portal-web -o jsonpath={.status.availableReplicas}", default_calls)

        result, configured_calls, _, _ = self.run_tool("--go", readiness_timeout=420)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("get deployment portal-web -o jsonpath={.status.availableReplicas}", configured_calls)

        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('READINESS_TIMEOUT_SECONDS=${PORTAL_READINESS_TIMEOUT_SECONDS:-300}', source)
        self.assertIn("wait_for_portal_availability", source)

    def test_portal_readiness_uses_available_replicas_not_rollout_watch(self):
        text = SCRIPT.read_text(encoding="utf-8")
        cleanup_start = text.index("cleanup() {")
        cleanup = text[cleanup_start : text.index("WRITERS_SCALED=0", cleanup_start)]
        self.assertIn("wait_for_portal_availability", cleanup)
        self.assertNotIn("rollout status", cleanup)

    def test_portal_availability_check_is_bounded_by_remaining_readiness_time(self):
        text = SCRIPT.read_text(encoding="utf-8")
        helper_start = text.index("wait_for_portal_availability() {")
        helper = text[helper_start : text.index("cleanup() {", helper_start)]

        self.assertIn("remaining=$((deadline - SECONDS))", helper)
        self.assertIn('kctl_with_deadline_timeout "$remaining"', helper)
        self.assertIn('sleep "$sleep_seconds"', helper)

    def test_availability_query_timeout_reports_a_safe_timeout_stage(self):
        result, _, _, evidence = self.run_tool("--go", fail_at="availability-timeout")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup_stage=portal-rollout-timeout", result.stdout)
        self.assertNotIn("portal-rollout-command", result.stdout)
        self.assertEqual(evidence, "")

    def test_portal_readiness_timeout_rejects_out_of_range_or_noncanonical_values(self):
        for value in ("119", "601", "0300", "invalid"):
            with self.subTest(value=value):
                result, calls, _, _ = self.run_tool("--go", readiness_timeout=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("scale deployment/portal-web --replicas=0", calls)

    def test_go_reports_fixed_progress_stages_without_private_diagnostics(self):
        result, _, _, _ = self.run_tool("--go")

        self.assertEqual(result.returncode, 0, result.stderr)
        for stage in (
            "portal_pvc_backup_stage=writer_pause",
            "portal_pvc_backup_stage=pvc_snapshot",
            "portal_pvc_backup_stage=remote_upload",
            "portal_pvc_backup_stage=remote_restore",
            "portal_pvc_backup_stage=restore_validation",
        ):
            self.assertIn(stage, result.stdout)
        self.assertNotIn("/tmp/", result.stdout)

    def test_availability_command_failure_removes_evidence_and_reports_fixed_failure(self):
        result, calls, _, evidence = self.run_tool("--go", fail_at="availability-command")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "\n".join((
            "portal_pvc_backup_stage=writer_pause",
            "portal_pvc_backup_stage=pvc_snapshot",
            "portal_pvc_backup_stage=remote_upload",
            "portal_pvc_backup_stage=remote_restore",
            "portal_pvc_backup_stage=restore_validation",
            "portal_pvc_backup_stage=portal-rollout-command",
            "portal_pvc_backup=FAIL",
        )))
        self.assertEqual(evidence, "")
        self.assertIn("scale deployment/portal-web --replicas=1", calls)

    def test_availability_timeout_has_a_safe_distinct_failure_stage(self):
        text = SCRIPT.read_text(encoding="utf-8")
        cleanup_start = text.index("cleanup() {")
        cleanup = text[cleanup_start : text.index("WRITERS_SCALED=0", cleanup_start)]
        self.assertIn("availability_status=$?", cleanup)
        self.assertIn("1) FAILURE_STAGE='portal-rollout-timeout'", cleanup)

    def test_availability_command_failure_reports_a_safe_command_stage(self):
        result, _, _, evidence = self.run_tool("--go", fail_at="availability-command")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup_stage=portal-rollout-command", result.stdout)
        self.assertEqual(evidence, "")

    def test_health_failure_removes_evidence_and_reports_fixed_failure(self):
        result, calls, _, evidence = self.run_tool("--go", fail_at="health")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "\n".join((
            "portal_pvc_backup_stage=writer_pause",
            "portal_pvc_backup_stage=pvc_snapshot",
            "portal_pvc_backup_stage=remote_upload",
            "portal_pvc_backup_stage=remote_restore",
            "portal_pvc_backup_stage=restore_validation",
            "portal_pvc_backup_stage=portal_health",
            "portal_pvc_backup=FAIL",
        )))
        self.assertEqual(evidence, "")
        self.assertIn("scale deployment/portal-web --replicas=1", calls)

    def test_restored_portal_health_uses_urllib_and_requires_http_200(self):
        result, calls, _, evidence = self.run_tool("--go")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("portal_pvc_backup=PASS", result.stdout)
        self.assertIn("exec portal-web-1", calls)
        self.assertNotIn("wget", calls)

    def test_lock_contention_uses_local_flock_without_kubernetes_lease_commands(self):
        result, calls, _, _ = self.run_tool("--go", lock_busy=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup_stage=lock", result.stdout)
        self.assertIn("portal_pvc_backup=FAIL", result.stdout)
        self.assertNotIn("scale deployment/portal-web", calls)
        self.assertNotIn("create -f", calls)
        self.assertNotIn("lease", calls)

    def test_non_200_health_blocks_evidence_and_reports_health_failure(self):
        result, calls, _, evidence = self.run_tool("--go", health_status=503)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "\n".join((
            "portal_pvc_backup_stage=writer_pause",
            "portal_pvc_backup_stage=pvc_snapshot",
            "portal_pvc_backup_stage=remote_upload",
            "portal_pvc_backup_stage=remote_restore",
            "portal_pvc_backup_stage=restore_validation",
            "portal_pvc_backup_stage=portal_health",
            "portal_pvc_backup=FAIL",
        )))
        self.assertEqual(evidence, "")
        self.assertIn("exec portal-web-1", calls)

    def test_remote_preflight_failure_prevents_scale_and_redacts_noisy_error(self):
        result, calls, _, evidence = self.run_tool("--go", fail_at="remote")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup_stage=remote-access", result.stdout)
        self.assertIn("portal_pvc_backup=FAIL", result.stdout)
        self.assertNotIn("scale deployment/portal-web", calls)
        self.assertNotIn("/private/", result.stdout + result.stderr)
        self.assertNotIn("fake-remote-secret", result.stdout + result.stderr)
        self.assertEqual(evidence, "")

    def test_remote_preflight_retries_one_timeout_then_completes_writer_cycle(self):
        """Removing timeout retry must fail before Portal writer pause and restore."""
        result, calls, _, _ = self.run_tool(
            "--go",
            remote_timeout_attempts=1,
        )

        self.assertEqual(result.returncode, 0, result.stderr + " calls=" + calls)
        self.assertEqual(calls.count("rclone lsd"), 2)
        writer_pause = "k3s kubectl -n personal-server scale deployment/portal-web --replicas=0"
        writer_restore = "k3s kubectl -n personal-server scale deployment/portal-web --replicas=1"
        call_lines = calls.splitlines()
        self.assertEqual(call_lines.count(writer_pause), 1)
        self.assertEqual(call_lines.count(writer_restore), 1)
        self.assertLess(calls.rindex("rclone lsd"), calls.index("\n" + writer_pause))

    def test_remote_preflight_timeout_exhaustion_stops_before_writer_pause(self):
        """Removing the retry limit must allow an unbounded preflight loop."""
        result, calls, _, evidence = self.run_tool(
            "--go",
            remote_timeout_attempts=2,
            rclone_retry_count=1,
            rclone_retry_backoff=1,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup_stage=remote-timeout", result.stdout)
        self.assertEqual(calls.count("rclone lsd"), 2)
        self.assertNotIn("scale deployment/portal-web", calls)
        self.assertEqual(evidence, "")

    def test_remote_preflight_non_timeout_failure_is_not_retried(self):
        """Retrying any non-timeout remote failure would delay safe error classification."""
        result, calls, _, _ = self.run_tool(
            "--go", fail_at="remote", rclone_retry_count=1, rclone_retry_backoff=1
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup_stage=remote-access", result.stdout)
        self.assertEqual(calls.count("rclone lsd"), 1)
        self.assertNotIn("scale deployment/portal-web", calls)

    def test_remote_preflight_rejects_noncanonical_or_out_of_range_retry_settings(self):
        """Dropping preflight setting validation would permit unsafe timing or retry bounds."""
        invalid_settings = (
            {"rclone_timeout": "0"},
            {"rclone_timeout": "31"},
            {"rclone_timeout": "030"},
            {"rclone_retry_count": "2"},
            {"rclone_retry_count": "01"},
            {"rclone_retry_backoff": "0"},
            {"rclone_retry_backoff": "31"},
            {"rclone_retry_backoff": "05"},
        )
        for settings in invalid_settings:
            with self.subTest(settings=settings):
                result, calls, _, _ = self.run_tool("--go", **settings)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("scale deployment/portal-web", calls)

    def test_remote_preflight_reports_safe_config_password_category(self):
        result, calls, _, _ = self.run_tool(
            "--go",
            fail_at="remote",
            remote_error="Failed to decrypt config: bad password",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup_stage=remote-config-password", result.stdout)
        self.assertNotIn("Failed to decrypt config", result.stdout + result.stderr)
        self.assertNotIn("scale deployment/portal-web", calls)

    def test_in_cluster_remote_config_failure_reports_allowlisted_status(self):
        result, calls, _, _ = self.run_tool(
            "--go",
            execution_mode="in-cluster",
            fail_at="remote",
            remote_error="Failed to decrypt config: bad password",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("portal_pvc_backup_stage=remote-config-password", result.stdout)
        self.assertIn("kubectl -n monitoring patch configmap sre-telegram-backup-status", calls)
        self.assertIn("remote-config-password", calls)
        self.assertNotIn("Failed to decrypt config", calls)
        self.assertNotIn("scale deployment/portal-web", calls)

    def test_matching_k3s_pvc_evidence_skips_upload_after_staging(self):
        result, calls, _, _ = self.run_tool("--go", repeat=True, max_age=172800)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("backup_upload=SKIPPED_UNCHANGED", result.stdout)
        self.assertIn("portal_pvc_backup_stage=pvc_snapshot", result.stdout)
        self.assertNotIn("portal_pvc_backup_stage=remote_upload", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 2)
        self.assertGreaterEqual(calls.count("exec -i"), 4)

    def test_non_k3s_evidence_is_not_reused(self):
        result, calls, _, _ = self.run_tool("--go", repeat=True, max_age=172800, second_runtime="compose-local")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)

    def test_midday_expiry_requires_new_daily_backup_and_restore(self):
        """Seven hours of validity cannot cover the next daily backup."""
        result, calls, _, evidence = self.run_tool(repeat=True, second_evidence_remaining=25200)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertIn("portal_pvc_backup_stage=restore_validation", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)
        values = dict(line.split("=", 1) for line in evidence.splitlines())
        self.assertEqual(values["restore_status"], "success")

    def test_short_override_cannot_reintroduce_daily_freshness_gap(self):
        result, calls, _, _ = self.run_tool(repeat=True, second_evidence_remaining=25200, refresh_window=1)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)

    def test_reuse_requires_time_for_next_daily_job_to_complete(self):
        result, calls, _, _ = self.run_tool(repeat=True, max_age=172800, second_evidence_remaining=90000)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)

    def test_long_lived_evidence_reuse_respects_daily_completion_boundary(self):
        for remaining, skipped in ((101340, False), (101460, True)):
            with self.subTest(remaining=remaining):
                result, calls, _, _ = self.run_tool(repeat=True, max_age=172800, second_evidence_remaining=remaining)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual("SKIPPED_UNCHANGED" in result.stdout, skipped)
                self.assertEqual(calls.count("rclone copyto"), 2 if skipped else 4)

    def test_failed_daily_restore_does_not_publish_fresh_evidence(self):
        result, calls, _, evidence = self.run_tool(repeat=True, second_evidence_remaining=25200, second_fail_at="restore")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(evidence, "")
        self.assertIn("scale deployment/portal-web --replicas=1", calls)

    def test_daily_horizon_checks_age_even_with_later_explicit_expiry(self):
        result, calls, _, _ = self.run_tool(repeat=True, second_evidence_remaining=172800, second_evidence_age=3600)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)

    def test_failed_daily_refresh_does_not_publish_fresh_evidence(self):
        result, calls, _, evidence = self.run_tool(repeat=True, second_evidence_remaining=25200, second_fail_at="upload")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(evidence, "")
        self.assertIn("scale deployment/portal-web --replicas=1", calls)

    def test_near_expiry_evidence_requires_new_backup_and_restore(self):
        """Reusing evidence that expires eight minutes later must not skip the daily refresh."""
        result, calls, _, evidence = self.run_tool(repeat=True, second_evidence_remaining=480)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertIn("portal_pvc_backup_stage=remote_upload", result.stdout)
        self.assertIn("portal_pvc_backup_stage=restore_validation", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)
        values = dict(line.split("=", 1) for line in evidence.splitlines())
        expiry = datetime.strptime(values["evidence_expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        self.assertGreater((expiry - datetime.now(timezone.utc)).total_seconds(), 86000)

    def test_near_max_age_evidence_requires_new_backup_despite_later_expiry(self):
        """A distant explicit expiry must not conceal the backup age limit."""
        result, calls, _, _ = self.run_tool(repeat=True, second_evidence_age=86000)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)

    def test_failure_diagnostics_include_only_fixed_backup_status_labels(self):
        output = "\n".join(("portal_pvc_backup_stage=writer_pause",
                            "private-fixture-value fake:/private/fixture",
                            "portal_pvc_backup_stage=private-fixture-value",
                            "pvc_backup_retention=FAIL", "portal_pvc_backup_stage=retention",
                            "portal_pvc_backup=PASS", "backup_upload=private-fixture-value"))
        summary = safe_backup_stdout(output)
        self.assertEqual(summary, "portal_pvc_backup_stage=writer_pause | pvc_backup_retention=FAIL | "
                         "portal_pvc_backup_stage=retention | portal_pvc_backup=PASS")
        self.assertNotIn("private-fixture-value", summary)
        self.assertNotIn("fake:", summary)

    def test_in_cluster_repeated_refresh_does_not_wait_on_stale_writer_state(self):
        """A second refresh must observe its own scale-down before its bounded wait."""
        result, calls, _, _ = self.run_tool(
            execution_mode="in-cluster",
            repeat=True,
            second_evidence_age=86000,
            command_timeout=15,
        )

        self.assertEqual(result.returncode, 0, "stdout_status=" + safe_backup_stdout(result.stdout))
        self.assertEqual(calls.count("scale deployment/portal-web --replicas=0"), 2)
        self.assertEqual(calls.count("scale deployment/portal-web --replicas=1"), 2)

    def test_future_backup_and_restore_timestamps_are_not_reused(self):
        """Checking only the future refresh deadline must not accept future-dated evidence."""
        result, calls, _, _ = self.run_tool(repeat=True, max_age=172800, second_evidence_age=-300)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertIn("portal_pvc_backup_stage=restore_validation", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)

    def test_refresh_window_override_controls_unchanged_skip(self):
        """A larger completion window can reject otherwise reusable two-day evidence."""
        result, calls, _, _ = self.run_tool(repeat=True, max_age=172800, refresh_window=86400)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(calls.count("rclone copyto"), 4)

    def test_failed_near_expiry_refresh_does_not_extend_evidence(self):
        """Upload failure during renewal must not produce fresh success evidence."""
        result, calls, _, evidence = self.run_tool(repeat=True, second_evidence_remaining=480, second_fail_at="upload")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("SKIPPED_UNCHANGED", result.stdout)
        self.assertEqual(evidence, "")
        self.assertIn("scale deployment/portal-web --replicas=1", calls)

    def test_invalid_refresh_window_blocks_before_writer_scaling(self):
        """Malformed or unbounded overrides must fail before any writer downtime."""
        for value in ("0", "-1", "86401", "3600x", "03600", "999999999999999999999999"):
            with self.subTest(value=value):
                result, calls, _, _ = self.run_tool(refresh_window=value)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("scale deployment/portal-web", calls)

    def test_go_stream_failure_restores_original_replica_and_deletes_reader(self):
        result, calls, _, evidence = self.run_tool("--go", fail_at="stream")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)
        self.assertIn("kubectl -n personal-server delete pod", calls)
        self.assertEqual(evidence, "")

    def test_go_does_not_pass_the_backup_lock_to_stream_or_remote_transfer_children(self):
        """Interrupted child commands must not retain the parent backup lock."""
        result, _, _, _ = self.run_tool("--go", assert_lock_fd_closed=True)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("portal_pvc_backup=PASS", result.stdout)

    def test_timeout_supervisor_terminates_the_entire_kubernetes_command_session(self):
        """A timed-out kubectl exec must not leave a reader process behind."""
        text = SCRIPT.read_text(encoding="utf-8")
        timeout_helper = text[text.index("run_timeout() {") : text.index("kctl() {")]

        self.assertIn('python3 -c "$TIMEOUT_SUPERVISOR" "$seconds" 10 "$@" 9>&-', timeout_helper)
        self.assertIn('python3 -c "$TIMEOUT_SUPERVISOR" "$seconds" 0 "$@" 9>&-', timeout_helper)
        self.assertIn('run_unlocked() { "$@" 9</dev/null; }', text)
        self.assertIn("process_group=0", text)
        self.assertNotIn("start_new_session=True", text)
        self.assertIn("os.killpg(process.pid, signal_to_send)", text)
        self.assertIn("process.wait(timeout=seconds)", text)
        self.assertIn("PR_SET_PDEATHSIG = 1", text)
        self.assertIn("libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)", text)
        self.assertIn("signal.signal(signal.SIGINT, on_signal)", text)

    def test_parent_only_term_stops_transfer_before_writer_restore_and_releases_lock(self):
        result, calls, _, evidence = self.run_tool(send_signal=True, signal_when="upload", assert_stream_child_stopped=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)
        self.assertIn("portal_pvc_backup=FAIL", result.stdout)
        self.assertNotIn("portal_pvc_backup=PASS", result.stdout)
        self.assertEqual(evidence, "")

    def test_in_cluster_parent_term_stops_upload_cleans_copy_and_preserves_origin(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name).resolve();root.chmod(0o700)
            source = root / "original";source.write_bytes(b"RCLONE_ENCRYPT_V0:\nsynthetic-original\n")
            work = root / "config-work";work.mkdir(mode=0o700)
            harness = root / "verifier.sh"
            # Unit fixture replaces only the unavailable macOS tmpfs probe.
            text = SCRIPT.read_text().replace("require(memory_backed(root))", "require(True)")
            text = text.replace('SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)', "SCRIPT_DIR=" + shlex.quote(str(SCRIPT.parent)))
            harness.write_text(text)
            with patch(__name__ + ".SCRIPT", harness):
                result, calls, _, evidence = self.run_tool(execution_mode="in-cluster", send_signal=True, signal_when="upload", assert_stream_child_stopped=True, rclone_config_file=str(source), rclone_password_command="/usr/bin/true", rclone_config_work_dir=str(work))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("scale deployment/portal-web --replicas=1", calls)
            self.assertEqual(list(work.iterdir()), [])
            self.assertEqual(source.read_bytes(), b"RCLONE_ENCRYPT_V0:\nsynthetic-original\n")
            self.assertNotIn("synthetic-original", result.stdout + result.stderr)
            self.assertEqual(evidence, "")

    def test_signal_terminates_an_in_flight_pvc_stream_process_group(self):
        """Interrupting the controller must also stop its live kubectl stream child."""
        result, _, _, _ = self.run_tool(
            "--go",
            send_signal=True,
            hang_stream=True,
            signal_when="stream",
            assert_stream_child_stopped=True,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("portal_pvc_backup=PASS", result.stdout)

    def test_go_upload_failure_restores_original_replica_and_deletes_reader(self):
        result, calls, _, evidence = self.run_tool("--go", fail_at="upload")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)
        self.assertIn("delete pod", calls)
        self.assertNotIn("fake-upload-secret", result.stdout + result.stderr)
        self.assertNotIn("/private/noisy/path", result.stdout + result.stderr)
        self.assertEqual(evidence, "")

    def test_reader_manifest_is_read_only_and_never_restarts(self):
        result, _, manifest, _ = self.run_tool("--go", fail_at="reader")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image: busybox", manifest)
        self.assertIn("restartPolicy: Never", manifest)
        self.assertGreaterEqual(manifest.count("readOnly: true"), 2)


    def test_in_cluster_generic_list_completes_backup_and_writer_cycle(self):
        result, calls, _, evidence = self.run_tool(execution_mode="in-cluster", pod_list_kind="List")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("portal_pvc_backup=PASS", result.stdout)
        self.assertIn("scale deployment/portal-web --replicas=0", calls)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)
        self.assertTrue(evidence)

    def test_generic_list_keeps_terminating_writer_guard(self):
        result, calls, _, evidence = self.run_tool(execution_mode="in-cluster", pod_list_kind="List", fail_at="terminating-writer", writer_termination_timeout=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("create -f", calls)
        self.assertIn("scale deployment/portal-web --replicas=1", calls)
        self.assertFalse(evidence)

    def test_in_cluster_rejects_wrong_kind_and_malformed_list_before_pause(self):
        for kind, failure in (("Pod", ""), ("JobList", ""), ("List", "pod-list-malformed-items"), ("List", "pod-list-malformed-metadata")):
            with self.subTest(kind=kind, failure=failure):
                result, calls, _, evidence = self.run_tool(execution_mode="in-cluster", pod_list_kind=kind, fail_at=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("portal_pvc_backup_stage=writer-observation", result.stdout)
                self.assertNotIn("scale deployment/portal-web", calls)
                self.assertFalse(evidence)


class EncryptedConfigScratchTests(unittest.TestCase):
    def setUp(self):
        source = SCRIPT.read_text().split("RCLONE_CONFIG_HELPER=$(cat <<'PY_RCLONE_CONFIG'\n", 1)[1].split("\nPY_RCLONE_CONFIG\n)", 1)[0]
        self.helper = {"__name__": "config_tests"}
        exec(compile(source, "credential-helper", "exec"), self.helper)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.root.chmod(0o700)
        self.original = self.root / "original"
        self.original.write_bytes(b"# encrypted fixture\nRCLONE_ENCRYPT_V0:\nsynthetic-ciphertext\n")
        self.before = self.original.read_bytes()
        self.work = self.root / "work"
        self.work.mkdir(mode=0o700)
        self.helper["memory_backed"] = lambda path: True

    def prepare(self):
        folder, digest, identity = self.helper["prepare"](self.original, self.work)
        return Path(folder), digest, identity

    def test_encrypted_refresh_uses_private_copy_preserves_origin_and_cleans(self):
        folder, digest, identity = self.prepare()
        config = folder / "rclone.conf"
        self.assertEqual(config.read_bytes(), self.before)
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        config.write_bytes(b"RCLONE_ENCRYPT_V0:\nrefreshed-synthetic-ciphertext\n")
        self.helper["verify"](self.original, folder, digest, identity)
        self.assertEqual(self.original.read_bytes(), self.before)
        self.helper["cleanup"](folder, identity)
        self.assertFalse(folder.exists())

    def test_refresh_rejects_plaintext_mode_symlink_size_and_hardlink(self):
        for mutation in ("plaintext", "mode", "symlink", "size", "hardlink"):
            with self.subTest(mutation=mutation):
                folder, digest, identity = self.prepare()
                config = folder / "rclone.conf"
                if mutation == "plaintext": config.write_bytes(b"[gdrive]\ntoken=synthetic\n")
                elif mutation == "mode": config.chmod(0o644)
                elif mutation == "symlink": config.unlink(); config.symlink_to(self.original)
                elif mutation == "size": config.write_bytes(b"x" * (self.helper["MAX_CONFIG_BYTES"] + 1))
                else: os.link(config, folder / "linked")
                with self.assertRaises((ValueError, OSError)):
                    self.helper["verify"](self.original, folder, digest, identity)
                self.helper["cleanup"](folder, identity)
                self.assertEqual(self.original.read_bytes(), self.before)
                self.assertFalse(folder.exists())

    def test_wrong_origin_or_directory_inode_fails_closed(self):
        folder, digest, identity = self.prepare()
        self.original.write_bytes(b"RCLONE_ENCRYPT_V0:\nchanged-generation\n")
        with self.assertRaises(ValueError): self.helper["verify"](self.original, folder, digest, identity)
        with self.assertRaises(ValueError): self.helper["cleanup"](folder, "0:0")
        self.assertTrue(folder.exists())
        self.helper["cleanup"](folder, identity)

    def test_invalid_source_or_nonmemory_root_never_creates_copy(self):
        for raw in (b"[gdrive]\n", b"x" * (self.helper["MAX_CONFIG_BYTES"] + 1)):
            self.original.write_bytes(raw)
            with self.assertRaises(ValueError): self.prepare()
            self.assertEqual(list(self.work.iterdir()), [])
        self.original.write_bytes(self.before)
        self.helper["memory_backed"] = lambda path: False
        with self.assertRaises(ValueError): self.prepare()
        self.work.chmod(0o755)
        self.helper["memory_backed"] = lambda path: True
        with self.assertRaises(ValueError): self.prepare()
        self.assertEqual(list(self.work.iterdir()), [])

    def test_projected_secret_resolves_one_generation_and_detects_rotation(self):
        projected = self.root / "projected"
        projected.symlink_to(self.original)
        folder, digest, identity = self.helper["prepare"](projected, self.work)
        self.assertEqual((Path(folder) / "rclone.conf").read_bytes(), self.before)
        next_generation = self.root / "next"
        next_generation.write_bytes(b"RCLONE_ENCRYPT_V0:\nnext-generation\n")
        projected.unlink(); projected.symlink_to(next_generation)
        with self.assertRaises(ValueError): self.helper["verify"](projected, folder, digest, identity)
        self.assertEqual(self.original.read_bytes(), self.before)
        self.helper["cleanup"](folder, identity)

    def test_real_term_runs_producer_cleanup_and_preserves_original(self):
        folder, digest, identity = self.prepare()
        marker = self.root / "ready"
        prefix = SCRIPT.read_text().split('case "${1:-}" in', 1)[0]
        harness = self.root / "term-harness.sh"
        harness.write_text(prefix + "\n" + "\n".join([
            "MODE=--check",
            "RCLONE_CONFIG_SCRATCH=" + shlex.quote(str(folder)),
            "RCLONE_CONFIG_SOURCE_SHA=" + shlex.quote(digest),
            "RCLONE_CONFIG_DIR_ID=" + shlex.quote(identity),
            "trap cleanup EXIT",
            "trap 'exit 130' TERM",
            "touch " + shlex.quote(str(marker)),
            "while :; do sleep 0.1; done",
        ]) + "\n")
        env = {**os.environ, "PORTAL_RCLONE_CONFIG_FILE": str(self.original), "TMPDIR": str(self.root),
               "PORTAL_AGE_RECIPIENT": str(self.root / "recipient"),
               "PORTAL_AGE_IDENTITY": str(self.root / "identity"),
               "PORTAL_BACKUP_STATE_DIR": str(self.root / "state")}
        process = subprocess.Popen(["bash", str(harness)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while not marker.exists() and process.poll() is None and time.monotonic() < deadline: time.sleep(0.01)
            self.assertTrue(marker.exists())
            process.send_signal(signal.SIGTERM)
            stdout, stderr = process.communicate(timeout=5)
            self.assertNotEqual(process.returncode, 0)
            self.assertIn("portal_pvc_backup=FAIL", stdout)
            self.assertNotIn("synthetic-ciphertext", stdout + stderr)
            self.assertFalse(folder.exists())
            self.assertEqual(self.original.read_bytes(), self.before)
        finally:
            if process.poll() is None: process.kill()
            process.communicate()

    def test_pre_registered_path_survives_prepare_cancellation_before_stdout(self):
        helper_source = SCRIPT.read_text().split("RCLONE_CONFIG_HELPER=$(cat <<'PY_RCLONE_CONFIG'\n", 1)[1].split("\nPY_RCLONE_CONFIG\n)", 1)[0]
        for group in (False, True):
            with self.subTest(group=group):
                marker = self.root / ("ready-group" if group else "ready-parent")
                modified = helper_source.replace("require(memory_backed(root))", "require(True)")
                modified = modified.replace("elif action=='prepare-only':prepare(*sys.argv[2:])", "elif action=='prepare-only':\n        prepare(*sys.argv[2:]);pathlib.Path(os.environ['PREPARE_READY']).touch();__import__('time').sleep(60)")
                prefix = SCRIPT.read_text().split('case "${1:-}" in', 1)[0]
                harness = self.root / "prepare-term.sh"
                harness.write_text(prefix + "\n" + "\n".join([
                    "MODE=--check", "RCLONE_CONFIG_HELPER=" + shlex.quote(modified),
                    "on_signal() {" + SCRIPT.read_text().split("on_signal() {", 1)[1].split("\n}\n", 1)[0] + "\n}",
                    "trap cleanup EXIT", "trap on_signal TERM", "prepare_rclone_credentials",
                ]) + "\n")
                env = {**os.environ, "PORTAL_BACKUP_EXECUTION_MODE": "in-cluster", "PORTAL_RCLONE_CONFIG_FILE": str(self.original), "PORTAL_RCLONE_PASSWORD_COMMAND": "/usr/bin/true", "PORTAL_RCLONE_CONFIG_WORK_DIR": str(self.work), "TMPDIR": str(self.root), "PREPARE_READY": str(marker)}
                process = subprocess.Popen(["bash", str(harness)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
                try:
                    deadline = time.monotonic() + 5
                    while not marker.exists() and process.poll() is None and time.monotonic() < deadline: time.sleep(0.01)
                    self.assertTrue(marker.exists())
                    if group: os.killpg(process.pid, signal.SIGTERM)
                    else: process.send_signal(signal.SIGTERM)
                    stdout, stderr = process.communicate(timeout=5)
                    self.assertNotEqual(process.returncode, 0)
                    self.assertIn("portal_pvc_backup=FAIL", stdout)
                    self.assertEqual(list(self.work.iterdir()), [])
                    self.assertEqual(self.original.read_bytes(), self.before)
                    self.assertNotIn("synthetic-ciphertext", stdout + stderr)
                finally:
                    if process.poll() is None: process.kill()
                    process.communicate()

    def test_preexisting_foreign_directory_and_marker_mismatch_are_never_deleted(self):
        folder = self.work / ("rclone-" + "a" * 32)
        folder.mkdir(mode=0o700)
        foreign = folder / "foreign";foreign.write_bytes(b"keep")
        with self.assertRaises(FileExistsError): self.helper["prepare"](self.original, self.work, folder)
        with self.assertRaises((OSError, ValueError)): self.helper["cleanup"](folder, "")
        self.assertEqual(foreign.read_bytes(), b"keep")
        folder2, digest, identity = self.prepare()
        marker = folder2 / "owner.json";marker.chmod(0o644)
        with self.assertRaises(ValueError): self.helper["cleanup"](folder2, "")
        self.assertTrue((folder2 / "rclone.conf").exists())
        marker.chmod(0o600);self.helper["cleanup"](folder2, "")
        self.helper["cleanup"](folder2, "")  # nonexistent is a safe no-op.

    def test_partial_cleanup_retains_marker_and_can_resume(self):
        folder, digest, identity = self.prepare()
        (folder / "payload2").write_bytes(b"synthetic")
        original_unlink = Path.unlink
        def interrupted(path, *args, **kwargs):
            if path.name == "payload2": raise OSError("synthetic interruption")
            return original_unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", interrupted):
            with self.assertRaises(OSError): self.helper["cleanup"](folder, identity)
        self.assertTrue((folder / "owner.json").exists())
        self.helper["cleanup"](folder, identity)
        self.assertFalse(folder.exists())

    def test_longest_mount_wins_over_parent_tmpfs(self):
        source = SCRIPT.read_text().split("RCLONE_CONFIG_HELPER=$(cat <<'PY_RCLONE_CONFIG'\n", 1)[1].split("\nPY_RCLONE_CONFIG\n)", 1)[0]
        ns = {"__name__": "mount_tests"}; exec(source, ns)
        info = self.root / "mountinfo"
        info.write_text("1 0 0:1 / / rw - ext4 disk rw\n2 1 0:2 / /run rw - tmpfs tmpfs rw\n")
        self.assertTrue(ns["memory_backed"](Path("/run/rclone-config"), info))
        info.write_text(info.read_text() + "3 2 0:3 / /run/rclone-config rw - ext4 disk rw\n")
        self.assertFalse(ns["memory_backed"](Path("/run/rclone-config"), info))

    def test_exit_and_term_keep_credentials_and_lock_until_retention_finishes(self):
        script = SCRIPT.read_text()
        cleanup = script.split("cleanup() {", 1)[1].split("\ntrap ", 1)[0]
        self.assertLess(cleanup.index("verify_rclone_config_copy"), cleanup.index("cleanup_rclone_config_copy"))
        self.assertLess(cleanup.index('scale "deployment/$DEPLOYMENT"'), cleanup.index("patch_in_cluster_evidence"))
        self.assertLess(cleanup.index("patch_in_cluster_evidence"), cleanup.index("--portal-evidence"))
        self.assertLess(cleanup.index("--portal-evidence"), cleanup.index("cleanup_rclone_config_copy"))
        self.assertLess(cleanup.index("cleanup_rclone_config_copy"), cleanup.index("exec 9>&-"))
        self.assertIn("trap cleanup EXIT", script)
        self.assertIn("TERM", script.split("on_signal()", 1)[1])


if __name__ == "__main__":
    unittest.main()
