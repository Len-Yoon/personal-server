"""Low-impact offline dependency checks of the N100's running image inventory."""
import fcntl
from collections import Counter
import hashlib
import json
import os
import re
import runpy
import select
import shutil
import signal
import subprocess
import tempfile
import time
import tarfile
from urllib.request import Request, urlopen
import uuid
from datetime import datetime, timezone
from pathlib import Path

OPS = runpy.run_path(str(Path(__file__).with_name("ops_images.py")))
ERRORS = OPS["ERRORS"] + (tarfile.TarError, EOFError, AttributeError)
STATE = OPS["STATE"]
TRIVY = OPS["TRIVY"]
MIB = 1024**2
LIMIT = 3072 * MIB
RATE = 8 * MIB
CACHE = STATE / "sbom"
RUN = ["docker", "run", "--rm", "--pull=never", "--read-only", "--cpus=0.5",
       "--memory=768m", "--memory-swap=768m", "--pids-limit=96", "--cap-drop=ALL",
       "--security-opt=no-new-privileges", "-u", f"{os.getuid()}:{os.getgid()}",
       "-e", "GOMAXPROCS=1", "-e", "GOMEMLIMIT=440MiB", "-v", "/tmp", "-e", "TRIVY_CACHE_DIR=/cache"]
OFFLINE = ["--cache-backend", "memory", "--offline-scan", "--skip-db-update",
           "--skip-java-db-update", "--quiet", "--timeout", "12m"]


class LargeImage(Exception):
    pass


class Busy(Exception):
    pass


def guard():
    try:
        mem = Path("/proc/meminfo").read_text()
        free = int(re.search(r"MemAvailable:\s+(\d+) kB", mem)[1])
        if free < 2560 * 1024 or shutil.disk_usage(STATE).free < 10 * 1024**3:
            raise Busy
        for resource in ("memory", "io"):
            data = Path("/proc/pressure", resource).read_text()
            if float(re.search(r"full avg10=([\d.]+)", data)[1]) >= 2:
                raise Busy
    except (OSError, ValueError, TypeError) as exc:
        raise Busy from exc


def wait_for_quiet():
    """During paced copies no child writes until the host has recovered."""
    for _ in range(24):
        try:
            guard()
            return
        except Busy:
            time.sleep(5)
    raise Busy


def disk_limits():
    device = OPS["execute"](["findmnt", "-n", "-o", "SOURCE", "-T", str(STATE)])
    if not re.fullmatch(r"/dev/[a-zA-Z0-9_-]+", device):
        raise Busy
    return ["--device-write-bps", device + ":16mb", "--device-read-bps", device + ":24mb"]


def pause_until_quiet(proc, name):
    if proc.poll() is not None:
        return
    try:
        subprocess.run(["docker", "pause", name], check=True, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        # The CLI may still be draining output after the container exited.
        # run() checks the final status. A live or stuck process must stop.
        proc.wait(timeout=2)
        return
    wait_for_quiet()
    subprocess.run(["docker", "unpause", name], check=True, timeout=10,
                   stdout=subprocess.DEVNULL)


def prepare_archive(archive):
    # Read large archives sequentially before Trivy seeks across their layers.
    # Do not pin pages. The kernel can reclaim them when needed.
    size = archive.stat().st_size
    if size < 128 * MIB:
        return
    with archive.open("rb") as src:
        copied = 0
        while copied < size:
            wait_for_quiet()
            for _ in range(8):
                block = src.read(MIB)
                if not block:
                    if copied != size:
                        raise ValueError("truncated image")
                    return
                copied += len(block)
                time.sleep(len(block) / RATE)


def run(args, directory, *, stream=False, seconds=780):
    """Throttle exports through a pipe. Check pressure even if no output arrives."""
    wait_for_quiet()
    name = "ps-audit-" + uuid.uuid4().hex
    if not stream:
        args = [*RUN, *disk_limits(), "--name", name, *args]
    start = last = time.monotonic()
    dest = directory / ("image.tar" if stream else "output")
    with dest.open("wb") as out, subprocess.Popen(
            args, stdout=subprocess.PIPE if stream else out,
            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL) as proc:
        try:
            flush_at = RATE
            while True:
                now = time.monotonic()
                if now - start > seconds:
                    raise Busy
                if now - last >= 1:
                    if stream:
                        wait_for_quiet()
                    else:
                        try:
                            guard()
                        except Busy:
                            pause_until_quiet(proc, name)
                    last = time.monotonic()
                if not stream:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.4)
                    continue
                if not select.select([proc.stdout], [], [], 0.5)[0]:
                    continue
                data = os.read(proc.stdout.fileno(), 256 * 1024)
                if not data:
                    break
                if out.tell() + len(data) > LIMIT:
                    raise Busy
                out.write(data)
                if out.tell() >= flush_at:
                    out.flush()
                    os.fdatasync(out.fileno())
                    flush_at = out.tell() + RATE
                time.sleep(len(data) / RATE)
            if proc.wait(timeout=10):
                raise ValueError("tool failed")
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            if not stream:
                subprocess.run(["docker", "kill", name], timeout=15,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            raise
    wait_for_quiet()
    return dest


def cache_path(key):
    if not re.fullmatch(r"(docker|k3s)/sha256:[0-9a-f]{64}", key):
        raise ValueError("invalid inventory key")
    identity = f"v1/{TRIVY}/{key}".encode()
    return CACHE / (hashlib.sha256(identity).hexdigest() + ".cdx.json")


def validate(bom):
    if bom.get("bomFormat") != "CycloneDX" or not isinstance(bom.get("components"), list):
        raise ValueError("invalid package list")
    return any(p.get("purl") and p.get("version") for p in bom["components"])


def packages(key, ref):
    target = cache_path(key)
    if target.is_symlink() or target.with_suffix(".sha256").is_symlink():
        raise ValueError("invalid cache location")
    if target.exists():
        try:
            cached = json.loads(target.read_bytes())
            if validate(cached) and target.with_suffix(".sha256").read_text() == fingerprint(key, cached):
                return target
        except (OSError, ValueError, TypeError, AttributeError):
            pass  # Rebuild incomplete or corrupt pairs from the pinned image.
    if key.startswith("docker/"):
        if ref != key.split("/")[1]:
            raise ValueError("unexpected image")
        cmd = ["docker", "image", "save", ref]
    else:
        if not ref.endswith("@" + key.split("/")[1]):
            raise ValueError("unexpected image")
        cmd = ["sudo", "-n", "k3s", "ctr", "-n", "k8s.io", "images", "export",
               "--local", "--platform", "linux/amd64", "/dev/stdout", ref]
    size = OPS["image_size"](key, ref)
    if not 0 < size <= 256 * MIB:
        raise LargeImage
    with tempfile.TemporaryDirectory(dir=STATE) as folder:
        path = Path(folder)
        archive = run(cmd, path, stream=True)
        prepare_archive(archive)
        output = run(["--network=none", "-v", f"{archive}:/image.tar:ro", TRIVY,
                      "image", "--cache-dir", "/tmp/cache", *OFFLINE, "--parallel", "1",
                      "--format", "cyclonedx", "--input", "/image.tar"], path)
        bom = json.loads(output.read_bytes())
        if not validate(bom):
            return None
        OPS["OPS"]["save"](target, bom)
        target.with_suffix(".sha256").write_text(fingerprint(key, bom))
    return target


def fingerprint(key, bom):
    payload = json.dumps(bom, sort_keys=True)
    return hashlib.sha256((key + payload).encode()).hexdigest()


def database_time(folder):
    if not (folder / "trivy.db").stat().st_size:
        raise ValueError("empty database")
    meta = json.loads((folder / "metadata.json").read_bytes())
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(meta["UpdatedAt"])).total_seconds()
    if not 0 <= age <= 36 * 3600:
        raise ValueError("database unavailable")
    return meta["UpdatedAt"]


def download_database(folder):
    # Pace both the compressed download and expansion. Kernel throttling alone can
    # saturate PSI during a large database update on the WSL virtual disk.
    base = "https://mirror.gcr.io/v2/aquasec/trivy-db/"
    manifest = Request(base + "manifests/2", headers={"Accept": "application/vnd.oci.image.manifest.v1+json"})
    with urlopen(manifest, timeout=20) as response:
        layer, = json.loads(response.read(65536))["layers"]
    digest = layer["digest"]
    if (not re.fullmatch("sha256:[a-f0-9]{64}", digest)
            or layer["mediaType"] != "application/vnd.aquasec.trivy.db.layer.v1.tar+gzip"
            or not 0 < layer["size"] <= 512 * MIB):
        raise ValueError("unexpected database layer")
    archive = folder / "database.gz"
    check = hashlib.sha256()
    with urlopen(base + "blobs/" + digest, timeout=30) as source, archive.open("xb") as out:
        paced_copy(source, out, layer["size"], check)
    if check.hexdigest() != digest[7:] or archive.stat().st_size != layer["size"]:
        raise ValueError("invalid database layer")
    (folder / "db").mkdir(mode=0o700)
    with tarfile.open(archive, "r|gz") as db:
        for member in db:
            name = member.name.removeprefix("./")
            if not member.isfile() or name not in {"metadata.json", "trivy.db"}:
                raise ValueError("invalid database entry")
            limit = LIMIT if name == "trivy.db" else 65536
            if not 0 < member.size <= limit:
                raise ValueError("invalid database size")
            with db.extractfile(member) as src, (folder / "db" / name).open("xb") as dst:
                paced_copy(src, dst, member.size)


def paced_copy(src, dst, limit, check=None):
    last = time.monotonic()
    while block := src.read(MIB):
        if dst.tell() + len(block) > limit:
            raise ValueError("oversized layer")
        if check is not None:
            check.update(block)
        dst.write(block)
        time.sleep(len(block) / RATE)
        if time.monotonic() - last >= 1:
            wait_for_quiet()
            last = time.monotonic()
    if dst.tell() != limit:
        raise ValueError("truncated layer")


def refresh(*, force=False):
    base = STATE / "db"
    active = base / "db"
    try:
        if not force:
            return database_time(active)
    except ERRORS:
        pass
    with tempfile.TemporaryDirectory(dir=base) as stage:
        folder = Path(stage)
        wait_for_quiet()
        download_database(folder)
        stamp = database_time(folder / "db")
        previous = folder / "old"
        if active.exists():
            active.rename(previous)
        try:
            (folder / "db").rename(active)
        except BaseException:
            if previous.exists() and not active.exists():
                previous.rename(active)
            raise
        return stamp


def assess(bom):
    if not bom:
        return {"unassessed": True, "reason": "no_packages"}
    with tempfile.TemporaryDirectory(dir=STATE) as folder:
        path = run(["--network=none", "-v", OPS["CACHE"] + ":ro",
                    "-v", f"{bom}:/bom.json:ro", TRIVY, "sbom", *OFFLINE,
                    "--scanners", "vuln", "--list-all-pkgs", "--format", "json", "--severity", "HIGH,CRITICAL",
                    "/bom.json"], Path(folder))
        report = json.loads(path.read_bytes())
        if not any(r.get("Packages") for r in report.get("Results") or []):
            return {"unassessed": True, "reason": "no_results"}
        counts = OPS["summarize"](report)
        # Compare identities, not totals. Persist no raw package list or targets in the summary.
        fingerprints = []
        for row in report["Results"]:
            for issue in row.get("Vulnerabilities", []):
                parts = [issue["VulnerabilityID"], issue["PkgName"], issue["Severity"]]
                if not all(isinstance(value, str) and value for value in parts):
                    raise ValueError("incomplete finding identity")
                fingerprints.append(hashlib.sha256(json.dumps(parts).encode()).hexdigest())
        return dict(counts, fingerprints=sorted(fingerprints))


def validated_rows(report):
    if (not isinstance(report, dict) or not isinstance(report.get("images"), dict) or not report["images"]
            or report.get("missing") != 0 or report.get("unassessed") != 0
            or any(report.get(k) for k in ("incomplete", "deferred", "inventory_changed"))):
        return None
    rows = {}
    for key, row in report["images"].items():
        if (not isinstance(row, dict) or row.get("unassessed") or row.get("unavailable")
                or not re.fullmatch(r"(k3s|docker)/sha256:[a-f0-9]{64}", key)
                or any(type(row.get(k)) is not int or row[k] < 0 for k in ("HIGH", "CRITICAL"))):
            return None
        ids = row.get("fingerprints")
        if (not isinstance(ids, list) or len(ids) != row["HIGH"] + row["CRITICAL"]
                or not all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in ids)):
            return None
        rows[key] = Counter(ids)
    return rows


def comparison(current, previous):
    rows = validated_rows(current)
    old = {} if previous is None else validated_rows(previous)
    if rows is None or old is None:
        return None
    same = rows.keys() & old.keys()
    return {"new": sum((rows[k] - old[k]).total() for k in same),
            "existing": sum((rows[k] & old[k]).total() for k in same),
            "absent": sum((old[k] - rows[k]).total() for k in same),
            "baseline": sum(rows[k].total() for k in rows.keys() - same),
            "comparable_images": len(same), "baseline_images": len(rows) - len(same),
            "retired_images": len(old) - len(same)}


def audit(*, refresh_db=False):
    result = {"at": datetime.now(timezone.utc).isoformat(), "images": {}, "missing": 0}
    OPS["OPS"]["save"](STATE / "images.json", dict(result, incomplete=True, missing=1))
    rows = result["images"]
    try:
        images, result["missing"] = OPS["inventory"]()
        if not images:
            raise ValueError("empty inventory")
        for key in images:
            rows[key] = {"unassessed": True, "reason": "pending"}
        result["database"] = refresh(force=True) if refresh_db else refresh()
        # Process cached entries first, leaving the largest uncached images until last.
        def priority(key):
            return (not cache_path(key).exists(), any(x in images[key] for x in
                    ("personal-server-grafana", "personal-server-prometheus:")))
        for key in sorted(images, key=priority):
            time.sleep(10)
            wait_for_quiet()
            try:
                rows[key] = assess(packages(key, images[key]))
            except LargeImage:
                rows[key] = {"unassessed": True, "reason": "large_image"}
            except ERRORS:
                rows[key] = {"unavailable": True}
                result["missing"] += 1
            print("progress", key[:19], {k: v for k, v in rows[key].items() if k != "fingerprints"}, flush=True)
        current, missing = OPS["inventory"]()
        if set(current) != set(images) or missing:
            result["inventory_changed"] = True
            result["missing"] += 1
    except Busy:
        result["deferred"] = True
        result["missing"] += 1
    except ERRORS:
        result["missing"] += 1
    result["unassessed"] = sum(bool(r.get("unassessed")) for r in rows.values())
    baseline = STATE / "images-complete.json"
    if validated_rows(result) is not None:
        try:
            previous = None
            if baseline.exists():
                previous = json.loads(baseline.read_bytes())
                if validated_rows(previous) is None:
                    raise ValueError("invalid baseline")
            result["comparison"] = comparison(result, previous)
        except (OSError, ValueError, RecursionError):
            result["comparison"] = None
        if result["comparison"] is None:
            result["comparison_error"] = True
        else:
            OPS["OPS"]["save"](baseline, result)
    OPS["OPS"]["save"](STATE / "images.json", result)
    findings = sum(r.get("HIGH", 0) + r.get("CRITICAL", 0) for r in rows.values())
    print(f"images={len(rows)} missing={result['missing']} unassessed={result['unassessed']} findings={findings}")
    return 2 if result.get("comparison") is None else int(bool(findings))


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh-db", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    CACHE.mkdir(mode=0o700, parents=True, exist_ok=True)
    (STATE / "db").mkdir(mode=0o700, exist_ok=True)
    with (STATE / "images.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return audit(refresh_db=args.refresh_db)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, OPS["terminate"])
    raise SystemExit(main())
