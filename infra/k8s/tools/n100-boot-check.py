#!/usr/bin/env python3
"""Bounded N100 reboot checks. Never restart a service or print its data."""
import importlib.util
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path


SPEC = importlib.util.spec_from_file_location(
    "boot_sequence", Path(__file__).with_name("pvc-backup-sequence.py"))
sequence = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = sequence
SPEC.loader.exec_module(sequence)

APPS = {"portal-web", "book-memo", "youtube-memo", "crawler-worker", "trade-results",
        "trade-results-collection-monitor"}
CLAIMS = {"trade-results-data"} | {claim for stage in sequence.STAGES.values() for claim in stage.claims}
SERVICES = ("pvc-backup-sequence", "car-care-backup", "trade-results-backup", "homeops-ledger-backup")
TIMERS = ("pvc-backup-sequence", "car-care-backup-monitor", "backup-tail-observer")


def units_ready(run, names, suffix):
    units = {f"personal-server-{name}.{suffix}" for name in names}
    output = run(["systemctl", "--user", "show", "--property=Id,LoadState,ActiveState,UnitFileState", *sorted(units)])
    for block in output.strip().split("\n\n"):
        row = dict(line.split("=", 1) for line in block.splitlines())
        units.remove(row["Id"])
        if row["LoadState"] != "loaded":
            return False
        if suffix == "timer":
            if row["ActiveState"] != "active" or row["UnitFileState"] != "enabled":
                return False
        elif row["ActiveState"] != "inactive":
            return False
    return not units


def before_boot(now, run, get):
    # Protect the nightly batch. Late runs still require idle units and complete receipts.
    if 2 <= now.hour < 4:
        return "BACKUP_WINDOW"
    expected_day = (now - timedelta(hours=2)).date().isoformat()
    with sequence.local_lock():
        if not units_ready(run, SERVICES, "service"):
            return "BACKUP_SERVICE"
        state = get("configmap/" + sequence.STATE_NAME)["data"]
        if (state["status"] != "completed" or state["current"] != "none" or
                state["run_date"] != expected_day or
                json.loads(state["results"]) != dict.fromkeys(sequence.ORDER, "passed")):
            return "BACKUP_SEQUENCE"
        for name, stage in sequence.STAGES.items():
            receipt = get("configmap/" + stage.status_name, stage.status_namespace)["data"]
            # Portal's relay receipt has no lock field. Other locks must explicitly be empty.
            if (receipt.get("lock_run_id", "" if name == "portal" else None) != "" or
                    receipt["status"] not in ("completed", "unchanged")):
                return "BACKUP_LOCK"
        accounts = {stage.name for stage in sequence.STAGES.values()}
        for job in get("jobs")["items"]:
            pod = job.get("spec", {}).get("template", {}).get("spec", {})
            if ("backup" in job["metadata"]["name"] or pod.get("serviceAccountName") in accounts):
                if sequence.terminal(job) is None:
                    return "BACKUP_JOB"
        for pod in get("pods")["items"]:
            if ("backup" in pod["metadata"]["name"] or pod.get("spec", {}).get("serviceAccountName") in accounts):
                if pod.get("status", {}).get("phase") not in ("Succeeded", "Failed"):
                    return "BACKUP_POD"
    return "PASS"


def after_boot(run, get):
    containers = ("personal-server-caddy-1", "personal-server-docker-socket-proxy-1",
                  "homeops-executor", "system-agent", "car-care-worker")
    states = run(["docker", "inspect", "--type", "container",
                  "--format", "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
                  *containers]).splitlines()
    if len(states) != len(containers) or any(row not in ("running healthy", "running none") for row in states):
        return "CONTAINER_NOT_READY"
    if not units_ready(run, TIMERS, "timer"):
        return "BACKUP_TIMER"
    apps = {d["metadata"]["name"]: d for d in get("deployments")["items"]}
    if not APPS <= apps.keys():
        return "APP_MISSING"
    for name, app in apps.items():
        desired = app["spec"]["replicas"]
        if desired == 0 and name not in APPS:
            continue
        status = app.get("status", {})
        if (desired < 1 or app["metadata"].get("deletionTimestamp") or
                status.get("observedGeneration") != app["metadata"]["generation"] or
                any(status.get(key) != desired for key in ("readyReplicas", "availableReplicas", "updatedReplicas"))):
            return "APP_NOT_READY"
    bound = {p["metadata"]["name"] for p in get("pvc")["items"]
             if not p["metadata"].get("deletionTimestamp") and p["status"]["phase"] == "Bound"}
    return "PASS" if CLAIMS <= bound else "PVC_NOT_BOUND"


def check(mode, now):
    deadline = time.monotonic() + 14

    def run(command):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return subprocess.check_output(command, timeout=remaining, text=True, stderr=subprocess.DEVNULL)

    def get(resource, namespace=sequence.NAMESPACE):
        return json.loads(run(["sudo", "-n", "k3s", "kubectl", "--request-timeout=5s",
                               "-n", namespace, "get", resource, "-o", "json"]))

    return before_boot(now, run, get) if mode == "--pre" else after_boot(run, get)


def main(args):
    if args not in (["--pre"], ["--post"]):
        return 2
    try:
        result = check(args[0], datetime.now(sequence.KST))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        result = "CHECK_UNAVAILABLE"
    print(result)
    return int(result != "PASS")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
