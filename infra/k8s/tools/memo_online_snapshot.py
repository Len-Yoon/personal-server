"""Capture a memo PVC into private scratch while the single writer stays up.

The source PVC must be mounted read-only. SQLite owns the journal/WAL view.
Require independent authentication state and historical copies to remain
unchanged across the database snapshot. Never fall back to stopping the app.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time


AUTH = "auth-rate-limit-state.json"
HISTORY = re.compile(r"\.deploy-backups(?:-secure|-[a-f0-9]{7,40})?")
MAX_BYTES = 1024 ** 3  # room for tar, ciphertext, download and restore in 10 GiB scratch


class CaptureError(RuntimeError):
    pass


def _inventory(root, database):
    result = {}
    historical = re.compile(re.escape(database) + r"(?:\.pre-cutover|\.bak-\d{8}-\d{6})")
    transient = {database + suffix for suffix in ("-journal", "-wal", "-shm")}
    for entry in root.iterdir():
        name = entry.name
        info = entry.lstat()
        if stat.S_ISDIR(info.st_mode) and HISTORY.fullmatch(name):
            result[entry] = info
            for folder in entry.iterdir():
                meta = folder.lstat()
                if not stat.S_ISDIR(meta.st_mode):
                    raise CaptureError("unexpected historical folder")
                result[folder] = meta
                for child in folder.iterdir():
                    meta = child.lstat()
                    if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1
                            or child.suffix not in {".sqlite3", ".json"}):
                        raise CaptureError("unexpected historical entry")
                    result[child] = meta
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise CaptureError("unexpected source entry")
        if (name in transient or name == database
                or re.fullmatch(r"\.auth-rate-limit-state\.json\.[a-f0-9]{16}\.tmp", name)):
            continue
        if name not in {AUTH, "." + AUTH + ".lock"} and not historical.fullmatch(name):
            raise CaptureError("unknown source file")
        result[entry] = info
    return result


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _database(source, destination, budget):
    deadline = time.monotonic() + 10
    # Open by name so SQLite can resolve adjacent WAL and shared memory.
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as reader:
        page_size = reader.execute("PRAGMA page_size").fetchone()[0]

        def progress(_status, _remaining, total):
            if total * page_size > budget or time.monotonic() >= deadline:
                raise CaptureError("database capture exceeded limit")

        with closing(sqlite3.connect(destination)) as writer:
            reader.backup(writer, pages=32, progress=progress, sleep=0.02)
            table = "books" if source.name == "book_memo.sqlite3" else "videos"
            if not writer.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                raise CaptureError("missing application table")
            # Convert only the scratch DB to a standalone file, even for WAL sources.
            if writer.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise CaptureError("database not standalone")


def capture(root: Path, output: Path, database: str) -> None:
    if (database not in {"book_memo.sqlite3", "youtube_memo.sqlite3"}
            or root.resolve() != root or not root.is_dir() or output.resolve().is_relative_to(root)):
        raise CaptureError("invalid source")
    source = root / database
    before = source.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise CaptureError("invalid database")
    files = _inventory(root, database)
    budget = MAX_BYTES - sum(info.st_size for info in files.values())
    if before.st_size > budget:
        raise CaptureError("capture too large")
    output.mkdir(mode=0o700)
    _database(source, output / database, budget)
    for entry, info in files.items():
        dest = output / entry.relative_to(root)
        if stat.S_ISDIR(info.st_mode):
            dest.mkdir(mode=0o700)
            continue
        fd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as original:
            if _version(os.fstat(fd)) != _version(info):
                raise CaptureError("source changed")
            with dest.open("xb") as copy:
                remaining = info.st_size
                while remaining:
                    chunk = original.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise CaptureError("truncated source file")
                    copy.write(chunk)
                    remaining -= len(chunk)
            if dest.stat().st_size != info.st_size or _version(os.fstat(fd)) != _version(info):
                raise CaptureError("source changed")
        if entry == root / AUTH:
            if info.st_size > 8 * 1024 ** 2 or not isinstance(json.loads(dest.read_bytes()), dict):
                raise CaptureError("invalid authentication state")
    if (not os.path.samestat(before, source.lstat())
            or {k: _version(v) for k, v in _inventory(root, database).items()}
            != {k: _version(v) for k, v in files.items()}):
        raise CaptureError("source changed")
