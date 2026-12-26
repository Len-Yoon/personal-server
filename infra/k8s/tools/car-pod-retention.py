"""Bounded, dry-run by default retention for completed car backup Pods."""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import runpy

SCHEDULE = Path(__file__).resolve().parents[3] / "car-care-worker/tools/automation/schedule.py"


def eligible(pod, now):
    meta = pod["metadata"]
    labels = meta.get("labels", {})
    status = pod.get("status", {})
    spec = pod["spec"]
    try:
        day = datetime.strptime(labels["personal-server/backup-date"], "%Y-%m-%d")
        containers = status["containerStatuses"]
        exit_info = containers[0]["state"]["terminated"]
        end = datetime.fromisoformat(exit_info["finishedAt"].replace("Z", "+00:00"))
        return (
            meta["namespace"] == "personal-server"
            and meta["name"] == "car-care-backup-" + day.strftime("%Y%m%d")
            and labels["personal-server/backup-stage"] == "car-care"
            and not any(meta.get(k) for k in ("ownerReferences", "finalizers", "deletionTimestamp"))
            and bool(meta["uid"]) and status["phase"] == "Succeeded"
            and spec["restartPolicy"] == "Never"
            and len(spec["containers"]) == len(containers) == 1
            and spec["containers"][0]["name"] == containers[0]["name"] == "backup"
            and spec["containers"][0]["command"] == [
                "python3", "-I", "-B", "/repo/car-care-worker/tools/automation/pod_runner.py"]
            and re.fullmatch(r"docker.io/library/personal-server-portal-pvc-backup@sha256:[a-f0-9]{64}",
                             spec["containers"][0]["image"])
            and exit_info["exitCode"] == 0 and end <= now - timedelta(days=14)
        )
    except (KeyError, IndexError, ValueError, TypeError):
        return False


def prune(api, now, apply):
    items = api.call(["-n", "personal-server", "get", "pods", "-l",
                      "personal-server/backup-stage=car-care", "-o", "json"])["items"]
    targets = sorted((p["metadata"]["name"], p["metadata"]["uid"]) for p in items if eligible(p, now))
    removed = 0
    if apply:
        for name, uid in targets[:5]:
            current = api.get(name)
            if current and eligible(current, now) and current["metadata"]["uid"] == uid:
                api.delete_pod(name, uid)
                removed += 1
    return len(targets), removed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    kube = runpy.run_path(str(SCHEDULE))["Kubernetes"]()
    count, deleted = prune(kube, datetime.now(timezone.utc), args.apply)
    print(f"eligible={count} delete_requested={deleted}")
