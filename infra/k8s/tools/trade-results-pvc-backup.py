#!/usr/bin/env python3
"""Upload an encrypted trade snapshot and rehearse restoration from its remote copy."""

import hashlib
import os
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


RECOVERY = Path(__file__).with_name("trade-results-recovery.py")
SOURCE = Path("/data/trade-results")
CREDENTIALS = Path("/run/secrets/trade-results-backup")
REMOTE = "gdrive:PersonalServer-encrypted-backups/trade-results"


def run(*args, timeout=60):
    # External failure messages can include provider details. Report a fixed stage instead.
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout).stdout


def capture(path):
    for attempt in range(3):
        try:
            run(sys.executable, "-B", str(RECOVERY), "snapshot", str(SOURCE), str(path))
            return
        except subprocess.CalledProcessError:
            if attempt == 2 or path.exists():
                raise
            time.sleep(2)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    os.umask(0o077)
    stage = "snapshot"
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex
    remote_object = f"{REMOTE}/{run_id}.json.age"
    rclone = ("rclone", "--config", str(CREDENTIALS / "rclone-config"),
              "--password-command", "/bin/cat /run/secrets/trade-results-backup/rclone-config-passphrase")
    try:
        with tempfile.TemporaryDirectory(prefix="trade-backup-") as directory:
            scratch = Path(directory)
            snapshot = scratch / "snapshot.json"
            cipher = scratch / "snapshot.age"
            capture(snapshot)

            stage = "encryption"
            run("age", "-R", str(CREDENTIALS / "age-recipient"), "-o", str(cipher), str(snapshot))
            cipher_hash = sha256(cipher)
            snapshot.unlink()

            stage = "remote_upload"
            run(*rclone, "copyto", "--immutable", str(cipher), remote_object, timeout=300)
            cipher.unlink()

            stage = "remote_download"
            downloaded = scratch / "download.age"
            run(*rclone, "copyto", remote_object, str(downloaded), timeout=300)
            if sha256(downloaded) != cipher_hash:
                raise ValueError("ciphertext digest mismatch")

            stage = "isolated_restore"
            restored = scratch / "from-remote.json"
            run("age", "-d", "-i", str(CREDENTIALS / "age-identity"), "-o", str(restored), str(downloaded))
            evidence = run(sys.executable, "-B", str(RECOVERY), "verify", str(restored)).strip()
            if not evidence.startswith("trade_results_recovery=PASS "):
                raise ValueError("missing restore evidence")
            print(evidence)
            print(f"trade_results_backup=PASS run={run_id} ciphertext_sha256={cipher_hash}")
    except (OSError, ValueError, subprocess.SubprocessError):
        print(f"trade_results_backup=FAIL stage={stage}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
