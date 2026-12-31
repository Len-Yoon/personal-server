#!/usr/bin/env python3
"""Capture and check the independent HomeOps executor restart ledger."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time


REMOTE = "gdrive:PersonalServer-encrypted-backups/homeops-executor"
CREDENTIALS = Path("/run/secrets/homeops-backup")
SOURCE = Path("/source/restarts.sqlite3")
MAX_BYTES = 128 * 1024 * 1024
STATES = ("inflight", "completed", "expired")


def open_db(path):
    if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= MAX_BYTES:
        raise ValueError("invalid restart ledger file")
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5))


def inspect(path):
    with open_db(path) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("restart ledger integrity check failed")
        columns = [row[1] for row in db.execute("PRAGMA table_info(restart_claims)")]
        if columns != ["request_id", "payload_hash", "created_at", "state", "result"]:
            raise ValueError("restart claims schema mismatch")
        counts = dict(db.execute("SELECT state, count(*) FROM restart_claims GROUP BY state"))
        if counts.keys() - set(STATES):
            raise ValueError("unrecognized restart claim state")
        rows = db.execute("SELECT request_id, payload_hash, created_at, state, result "
                          "FROM restart_claims ORDER BY request_id")
        fingerprint = hashlib.sha256()
        for row in rows:
            fingerprint.update(json.dumps(row, ensure_ascii=True, separators=(",", ":")).encode() + b"\n")
    return counts, fingerprint.hexdigest()


def snapshot(source, target):
    deadline = time.monotonic() + 30

    def bounded_progress(_status, _remaining, pages):
        if pages > page_limit or time.monotonic() > deadline:
            raise ValueError("restart ledger snapshot limit")

    with open_db(source) as db:
        page_limit = MAX_BYTES // db.execute("PRAGMA page_size").fetchone()[0]
        # Publish a fresh verified copy without replacing an existing restore point.
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            candidate = Path(directory) / "ledger.sqlite3"
            with closing(sqlite3.connect(candidate)) as backup:
                db.backup(backup, pages=128, progress=bounded_progress, sleep=0.05)
            candidate.chmod(0o600)
            inspect(candidate)
            os.link(candidate, target)


def verify(source):
    expected = inspect(source)
    with tempfile.TemporaryDirectory(prefix="homeops-restore-") as directory:
        restored = Path(directory) / "restarts.sqlite3"
        snapshot(source, restored)
        if inspect(restored) != expected:
            raise ValueError("restart claim counts differ")
        with closing(sqlite3.connect(restored)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute('CREATE TABLE "__isolated_backup_probe__"(value TEXT)')
            db.execute('INSERT INTO "__isolated_backup_probe__" VALUES (?)', ("ok",))
            if db.execute('SELECT value FROM "__isolated_backup_probe__"').fetchall() != [("ok",)]:
                raise ValueError("isolated write failed")
            db.rollback()
    return {state: expected[0].get(state, 0) for state in STATES}


def command(*arguments, timeout=60, check=True):
    return subprocess.run(arguments, capture_output=True, timeout=timeout, check=check)


def digest(path):
    with path.open("rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest()


def run_remote_backup():
    day = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    remote = f"{REMOTE}/{day}.sqlite3.age"
    rclone = ("rclone", "--config", str(CREDENTIALS / "rclone-config"),
              "--password-command", f"/bin/cat {CREDENTIALS / 'rclone-config-passphrase'}")
    with tempfile.TemporaryDirectory(prefix="homeops-backup-") as directory:
        scratch = Path(directory)
        downloaded = scratch / "download.age"
        lookup = command(*rclone, "lsjson", "--stat", remote, timeout=80, check=False)
        uploaded_digest = None
        if lookup.returncode in (3, 4) or (lookup.returncode == 0 and json.loads(lookup.stdout) is None):
            source = scratch / "ledger.sqlite3"
            snapshot(SOURCE, source)
            cipher = scratch / "ledger.age"
            command("age", "-R", str(CREDENTIALS / "age-recipient"), "-o", str(cipher), str(source))
            source.unlink()
            uploaded_digest = digest(cipher)
            command(*rclone, "copyto", "--immutable", str(cipher), remote, timeout=250)
            cipher.unlink()
        else:
            lookup.check_returncode()
        remote_file = json.loads(command(*rclone, "lsjson", "--stat", remote, timeout=80).stdout)
        if (not isinstance(remote_file, dict) or remote_file.get("IsDir") is not False
                or type(remote_file.get("Size")) is not int
                or not 0 < remote_file["Size"] <= MAX_BYTES + 1024 * 1024):
            raise ValueError("remote ciphertext size out of bounds")
        command(*rclone, "copyto", remote, str(downloaded), timeout=250)
        if not 0 < downloaded.stat().st_size <= MAX_BYTES + 1024 * 1024:
            raise ValueError("remote ciphertext size out of bounds")
        downloaded_digest = digest(downloaded)
        if uploaded_digest is not None and downloaded_digest != uploaded_digest:
            raise ValueError("remote ciphertext digest differs")
        restored = scratch / "restored.sqlite3"
        command("age", "-d", "-i", str(CREDENTIALS / "age-identity"), "-o", str(restored), str(downloaded))
        counts = verify(restored)
    mode = "uploaded" if uploaded_digest is not None else "existing"
    print(f"homeops_ledger_backup=PASS date={day} mode={mode} "
          + " ".join(f"{state}={count}" for state, count in counts.items())
          + f" ciphertext_sha256={downloaded_digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    capture = commands.add_parser("snapshot")
    capture.add_argument("source", type=Path)
    capture.add_argument("target", type=Path)
    commands.add_parser("verify").add_argument("source", type=Path)
    commands.add_parser("backup")
    arguments = parser.parse_args()
    os.umask(0o077)
    try:
        if arguments.mode == "snapshot":
            snapshot(arguments.source, arguments.target)
            print("homeops_ledger_snapshot=PASS")
        elif arguments.mode == "verify":
            counts = verify(arguments.source)
            print("homeops_ledger_restore=PASS " + " ".join(f"{state}={count}" for state, count in counts.items()))
        else:
            run_remote_backup()
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        print("homeops_ledger_backup_or_restore=FAIL", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
