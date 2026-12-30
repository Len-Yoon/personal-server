"""Check the bundled Prometheus plugin without installing or downloading it."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import subprocess

TOOLS = Path(__file__).parent
OPS = runpy.run_path(str(TOOLS / "ops_digest.py"))
KUBE = [*OPS["KUBE"], "-n", "monitoring", "exec"]
CATALOG = "https://grafana.com/api/plugins/prometheus/versions"
MANIFEST = "/usr/share/grafana/data/plugins-bundled/prometheus/plugin.json"


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", value):
        raise ValueError("invalid version")
    return tuple(map(int, value.split(".")))


def latest(items):
    candidates = []
    for item in items:
        if item.get("pluginSlug") != "prometheus" or item.get("status") != "active":
            continue
        package = (item.get("packages") or {}).get("linux-amd64") or {}
        if not re.fullmatch("[0-9a-f]{64}", package.get("sha256", "")):
            continue
        try:
            version(item.get("version"))
        except ValueError:
            continue
        candidates.append(item["version"])
    return max(candidates, key=version)


def read_versions():
    manifest = json.loads(subprocess.run(
        [*KUBE, "deployment/personal-server-monitoring-grafana", "-c", "grafana", "--", "cat", MANIFEST],
        check=True, capture_output=True, timeout=15).stdout)
    if manifest["id"] != "prometheus":
        raise ValueError("wrong plugin")
    installed = manifest["info"]["version"]
    version(installed)
    data = subprocess.run(
        ["/usr/bin/curl", "-q", "--fail", "--proto", "=https", "--max-time", "12",
         "--max-filesize", "2097152", CATALOG], check=True, capture_output=True, timeout=15).stdout
    return installed, latest(json.loads(data)["items"])


def deliver(text):
    # Reuse the existing in-container sender. No credentials cross the pod boundary.
    sender = runpy.run_path(str(TOOLS / "slo-followup-verification.py"))["SEND_CODE"]
    result = subprocess.run(
        [*KUBE, "-i", "deployment/sre-telegram-relay", "-c", "relay", "--", "python", "-c", sender],
        input=json.dumps({"text": text}).encode(), capture_output=True, timeout=28, check=True)
    return result.stdout.strip() == b"slo_followup_delivery=PASS"


def check(path, installed, candidate, notify, send):
    if version(candidate) <= version(installed):
        return "current"
    if path.exists() and version(json.loads(path.read_bytes())["notified"]) >= version(candidate):
        return "already_sent"
    if not notify:
        return "available"
    text = ("[Grafana 플러그인 새 버전]\n"
            f"Prometheus 데이터 소스  {installed} → {candidate}\n"
            "보안 경고 해결 여부와 호환성은 별도 확인이 필요합니다. 자동 설치하지 않았습니다.\n"
            + CATALOG)
    if not send(text):
        return "unconfirmed"
    OPS["save"](path, {"notified": candidate})
    return "sent"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--notify", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    path = OPS["STATE"] / "prometheus-release.json"
    try:
        installed, candidate = read_versions()
        if args.notify:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.with_suffix(".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                status = check(path, installed, candidate, True, deliver)
        else:
            status = check(path, installed, candidate, False, deliver)
        print(f"prometheus_release={status} installed={installed} latest={candidate}", flush=True)
        return int(status == "unconfirmed")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, subprocess.SubprocessError):
        print("prometheus_release=failed", flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
