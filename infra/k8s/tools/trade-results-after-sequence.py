#!/usr/bin/env python3
"""Run one validated trade backup after the daily sequence succeeds."""

import copy
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


NAME = "trade-results-pvc-backup"
NAMESPACE = "personal-server"
STATE = "pvc-backup-sequence-state"
IMAGE = "docker.io/library/personal-server-trade-results-pvc-backup@sha256:5226f73edf530364fa54faee171bcf265dbe27478ad4e3dfb9301127dee8329f"
MANIFEST = Path(__file__).resolve().parents[1] / "backup-automation" / f"{NAME}-cronjob.yaml"


def kubectl(*arguments, body=None):
    command = ["sudo", "-n", "k3s", "kubectl", "-n", NAMESPACE,
               "--request-timeout=15s", *arguments]
    result = subprocess.run(command, input=json.dumps(body) if body is not None else None,
                            capture_output=True, text=True, check=True, timeout=25)
    return json.loads(result.stdout) if result.stdout.strip() else None


def validate_template():
    live = kubectl("get", "cronjob", NAME, "-o", "json")
    expected = kubectl("create", "--dry-run=client", "-f", str(MANIFEST), "-o", "json")
    expected["metadata"]["name"] = NAME + "-validation"
    template = expected["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    template["containers"][0]["image"] = IMAGE
    dry_run = kubectl("create", "--dry-run=server", "-f", "-", "-o", "json", body=expected)
    if live["spec"] != dry_run["spec"] or live["spec"]["suspend"] is not True:
        raise ValueError("trade backup template does not match")
    return live


def make_job(template, day):
    metadata = template["metadata"]
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": f"{NAME}-{day.replace('-', '')}", "namespace": NAMESPACE,
                         "labels": {"personal-server/trade-backup-date": day},
                         "ownerReferences": [{"apiVersion": "batch/v1", "kind": "CronJob",
                                              "name": NAME, "uid": metadata["uid"], "controller": True}]},
            "spec": copy.deepcopy(template["spec"]["jobTemplate"]["spec"])}


def matching_job(job, desired):
    if job is None:
        return False
    # The API generates selectors and adds labels/annotations to the pod template.
    actual = copy.deepcopy(job["spec"])
    actual.pop("selector", None)
    actual_template = actual.pop("template")
    expected = desired["spec"]
    return (job["metadata"].get("name") == desired["metadata"]["name"]
            and job["metadata"].get("namespace") == NAMESPACE
            and job["metadata"].get("ownerReferences") == desired["metadata"]["ownerReferences"]
            and job["metadata"].get("labels", {}).get("personal-server/trade-backup-date")
            == desired["metadata"]["labels"]["personal-server/trade-backup-date"]
            and all(actual.get(key) == value for key, value in expected.items() if key != "template")
            and actual_template["spec"] == expected["template"]["spec"])


def completed_date():
    today = datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()
    state = kubectl("get", "configmap", STATE, "-o", "json")["data"]
    if (state.get("run_date") != today or state.get("status") != "completed"
            or state.get("current") != "none"):
        raise ValueError("daily backup sequence has not completed")
    return today


def run(mode):
    day = completed_date()
    cronjob = validate_template()
    desired = make_job(cronjob, day)
    name = desired["metadata"]["name"]
    if mode == "--check":
        rehearsal = kubectl("create", "--dry-run=server", "-f", "-", "-o", "json", body=desired)
        if not matching_job(rehearsal, desired):
            raise ValueError("trade backup Job does not match")
        return "trade_backup_handoff_check=PASS"

    selectors = ("get", "job", name, "--ignore-not-found", "-o", "json")
    job = kubectl(*selectors)
    if job is None:
        try:
            kubectl("create", "-f", "-", "-o", "json", body=desired)
        except subprocess.SubprocessError:
            pass  # Read back the deterministic Job if the response was lost.
    for _ in range(145):
        job = kubectl(*selectors)
        if not matching_job(job, desired):
            raise ValueError("unexpected trade backup Job")
        for condition in job.get("status", {}).get("conditions", []):
            if condition.get("status") != "True":
                continue
            if condition["type"] == "Complete":
                return f"trade_backup_handoff=PASS date={day}"
            if condition["type"] == "Failed":
                raise ValueError("trade backup Job failed")
        time.sleep(10)
    raise ValueError("trade backup Job did not finish")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"--check", "--go"}:
        sys.exit(2)
    try:
        print(run(sys.argv[1]))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print(f"trade_backup_handoff=FAIL type={type(error).__name__}", file=sys.stderr)
        sys.exit(1)
