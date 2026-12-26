"""Weekly local image inventory. Separate DB download from isolated archive scans."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import tempfile
import time

OPS = runpy.run_path(str(Path(__file__).with_name("ops_digest.py")))
STATE = OPS["STATE"]
TRIVY = "aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
RUN = ["docker", "run", "--rm", "--pull=never", "--read-only", "--cpus=0.75",
       "--memory=896m", "--memory-swap=896m", "-e", "GOMEMLIMIT=560MiB",
       "-e", "GOMAXPROCS=1", "--pids-limit=128", "--security-opt=no-new-privileges",
       "--cap-drop=ALL", "--user", str(os.getuid()), "-e", "TRIVY_CACHE_DIR=/cache", "-v", "/tmp"]
CACHE = str(STATE / "db") + ":/cache"
ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def execute(command, timeout=180):
    return subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=timeout, check=True).stdout.decode().strip()


MONITORS = ("alertmanager-personal-server-monitoring-alertmanager",
            "personal-server-monitoring-grafana", "personal-server-monitoring-kube-state-metrics",
            "personal-server-monitoring-operator", "personal-server-monitoring-prometheus-node-exporter",
            "prometheus-personal-server-monitoring-prometheus", "slo-observation-health", "sre-telegram-relay")


def workloads(pods):
    names = set()
    for pod in pods:
        for owner in pod["metadata"].get("ownerReferences", []):
            if owner.get("controller") and owner["kind"] in ("ReplicaSet", "DaemonSet", "StatefulSet"):
                name = owner["name"]
                names.add(name.rsplit("-", 1)[0] if owner["kind"] == "ReplicaSet" else name)
    return names


def resolve_ref(image, image_id, local):
    """Keep pinned digests. Only use the matching runtime repository for tag-only specs."""
    repository = re.sub(r":[^/:]+$", "", image.split("@")[0])
    ref = image if "@" in image else image_id
    if not re.fullmatch(r"[a-z0-9][\w.:/-]+@sha256:[a-f0-9]{64}", ref):
        return None
    canonical = re.sub(r":[^/:@]+@", "@", ref)
    if canonical.split("@")[0] != repository:
        return None
    return next((name for name in (ref, canonical) if name in local), None)


def inventory():
    local = set(execute(["sudo", "-n", "k3s", "ctr", "-n", "k8s.io",
                         "images", "ls", "-q"]).splitlines())
    images = {}
    missing = 0
    for namespace, expected in (("personal-server", OPS["APPS"]), ("monitoring", MONITORS)):
        pods = json.loads(execute([*OPS["KUBE"], "-n", namespace, "get", "pods",
                                   "--field-selector=status.phase=Running", "-o", "json"]))["items"]
        missing += len(set(expected) - workloads(pods))
        for pod in pods:
            status = pod.get("status", {})
            ids = {c["name"]: c.get("imageID", "") for group in ("containerStatuses", "initContainerStatuses")
                   for c in status.get(group, [])}
            for container in pod["spec"]["containers"] + pod["spec"].get("initContainers", []):
                ref = resolve_ref(container["image"], ids.get(container["name"], ""), local)
                if not ref:
                    missing += 1
                    continue
                images["k3s/" + ref.split("@")[1]] = ref
    for name in OPS["DOCKER"]:
        try:
            ref = execute(["docker", "container", "inspect", "--format",
                           "{{if .State.Running}}{{.Image}}{{end}}", name])
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", ref):
                raise ValueError
            images["docker/" + ref] = ref
        except ERRORS:
            missing += 1
    return images, missing


def summarize(report):
    if (report.get("SchemaVersion") == 2 and report.get("ArtifactType") == "container_image"
            and report.get("Results") in (None, [])):
        return {"unassessed": True}
    if not report.get("Results") or report.get("SchemaVersion") != 2:
        raise ValueError
    counts = {"HIGH": 0, "CRITICAL": 0}
    for result in report["Results"]:
        for issue in result.get("Vulnerabilities", []):
            counts[issue["Severity"]] += 1
    return counts


class HostBusy(Exception):
    pass


def image_size(key, ref):
    if key.startswith("docker/"):
        return int(execute(["docker", "image", "inspect", "--format", "{{.Size}}", ref]))
    listing = execute(["sudo", "-n", "k3s", "ctr", "-n", "k8s.io", "images", "ls"])
    for line in listing.splitlines():
        fields = line.split()
        if len(fields) >= 5 and fields[0] == ref:
            unit = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
            return int(float(fields[3]) * unit[fields[4]])
    raise ValueError


def scan(key, ref):
    with tempfile.TemporaryDirectory(dir=STATE) as folder:
        if shutil.disk_usage(folder).free < 5 * 1024**3:
            raise OSError
        archive = str(Path(folder) / "image.tar")
        if key.startswith("docker/"):
            execute(["docker", "image", "save", "-o", archive, ref])
        else:
            # The private 0700 directory contains a root-created file read by our UID.
            mask = os.umask(0o022)
            try:
                execute(["sudo", "-n", "k3s", "ctr", "-n", "k8s.io", "images", "export",
                         "--local", "--platform", "linux/amd64", archive, ref])
            finally:
                os.umask(mask)
        if defer_reason(ref):
            raise HostBusy
        data = execute([*RUN, "--network=none", "-v", CACHE + ":ro", "-v", folder + ":/input:ro",
                        TRIVY, "image", "--quiet", "--cache-backend", "memory", "--offline-scan",
                        "--skip-db-update", "--skip-java-db-update", "--scanners", "vuln",
                        "--parallel", "1", "--timeout", "3m", "--severity", "HIGH,CRITICAL",
                        "--format", "json", "--input", "/input/image.tar"], 210)
        return summarize(json.loads(data))


def terminate(*_):
    raise SystemExit(2)


def defer_reason(ref):
    # These two builds caused sustained disk contention on the small host.
    repo = ref.split("@")[0].rsplit("/", 1)[-1].split(":")[0]
    if repo in ("personal-server-grafana", "personal-server-prometheus"):
        return "large_image"
    memory = Path("/proc/meminfo").read_text()
    available = re.search(r"MemAvailable:\s+(\d+) kB", memory)
    if not available or int(available[1]) < 1536 * 1024:
        return "pressure"
    for resource in ("memory", "io"):
        lines = Path("/proc/pressure", resource).read_text().splitlines()
        full = next((line for line in lines if line.startswith("full ")), "")
        match = re.search(r"avg10=([0-9.]+)", full)
        if not match or float(match[1]) >= 5:
            return "pressure"
    return None


def main():
    (STATE / "db").mkdir(mode=0o700, parents=True, exist_ok=True)
    result = {"at": datetime.now(timezone.utc).isoformat(), "images": {}, "missing": 0}
    try:
        images, result["missing"] = inventory()
        if defer_reason(""):
            raise OSError
        execute([*RUN, "-v", CACHE, TRIVY, "image", "--download-db-only", "--quiet"], 300)
        busy = False
        for key, ref in images.items():
            if busy:
                result["images"][key] = {"unassessed": True, "reason": "pressure"}
                continue
            try:
                time.sleep(10)
                reason = defer_reason(ref)
                if reason == "pressure":
                    raise HostBusy
                if not reason and not 0 < image_size(key, ref) <= 200 * 1024**2:
                    reason = "large_image"
                if reason:
                    result["images"][key] = {"unassessed": True, "reason": reason}
                else:
                    result["images"][key] = scan(key, ref)
            except HostBusy:
                busy = True
                result["images"][key] = {"unassessed": True, "reason": "pressure"}
            except ERRORS:
                result["missing"] += 1
                result["images"][key] = {"unavailable": True}
    except ERRORS:
        result["missing"] += 1
    result["unassessed"] = sum(bool(row.get("unassessed")) for row in result["images"].values())
    OPS["save"](STATE / "images.json", result)
    findings = sum(row.get("HIGH", 0) + row.get("CRITICAL", 0) for row in result["images"].values())
    print("images=%d missing=%d unassessed=%d findings=%d" %
          (len(result["images"]), result["missing"], result["unassessed"], findings))
    return 2 if result["missing"] or result["unassessed"] else int(bool(findings))


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    raise SystemExit(main())
