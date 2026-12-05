#!/usr/bin/env python3
"""Capture and rehearse recovery of the trade-results ledger without deploying."""

import argparse
import csv
import fcntl
import hashlib
import io
import json
import os
import re
import stat
import sys
import tempfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path


SERVICE = Path(__file__).resolve().parents[3] / "trade-results"
sys.path.insert(0, str(SERVICE))
from app import ledger


LEDGER, COLLECTION, HISTORY = FILES = (
    "closed-trades.json", "closed-trades.collection.json", "closed-trades.history.json",
)
# Account for the largest canonical ledger and the additional JSON escaping.
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_HISTORY_BYTES = 8192
MAX_SNAPSHOT_BYTES = 2 * MAX_FILE_BYTES + 3 * MAX_HISTORY_BYTES


def open_regular(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("regular file required")
    return os.fdopen(fd, "rb")


def read_limited(path, limit):
    with open_regular(path) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file exceeds limit")
    return data


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def expected_report(rows):
    if not isinstance(rows, dict) or len(rows) > ledger.MAX_TRADES:
        raise ValueError("invalid ledger")
    months = {}
    currencies = set()
    for ticket, row in rows.items():
        if (not isinstance(row, dict) or set(row) - {"review"} != set(ledger.FIELDS)
                or any(not isinstance(row[name], str) for name in ledger.FIELDS)
                or ticket != row["ticket"]
                or not re.fullmatch(r"[1-9][0-9]{0,9}", ticket)
                or not re.fullmatch(r"[A-Za-z0-9_.+/#-]{1,40}", row["symbol"])
                or row["side"] not in {"BUY", "SELL"}
                or not re.fullmatch(r"[A-Z0-9]{2,8}", row["currency"])):
            raise ValueError("invalid trade row")
        if "review" in row:
            review = row["review"]
            if not isinstance(review, dict) or set(review) != {"note", "tags"}:
                raise ValueError("invalid trade review")
            ledger.validate_review(review["note"], review["tags"])
        currencies.add(row["currency"])
        close = datetime.fromisoformat(row["closed_at"])
        opened = datetime.fromisoformat(row["opened_at"])
        if opened.tzinfo is None or close.tzinfo is None or close < opened:
            raise ValueError("invalid trade timestamps")
        month = close.astimezone(ledger.KST).date().replace(day=1)
        net = sum((Decimal(row[name]) for name in ledger.MONEY), Decimal(0))
        if not net.is_finite():
            raise ValueError("invalid trade amount")
        count, current = months.get(month, (0, Decimal(0)))
        months[month] = (count + 1, current + net)
    if len(currencies) > 1:
        raise ValueError("mixed ledger currencies")
    return months


def rehearse(files):
    rows = json.loads(files[LEDGER])
    expected = expected_report(rows)
    with tempfile.TemporaryDirectory(prefix="trade-results-restore-") as temp:
        root = Path(temp)
        for name, data in files.items():
            with (root / name).open("xb") as stream:
                stream.write(data)
        path = root / LEDGER
        previous = os.environ.get("TRADE_RESULTS_LEDGER_PATH")
        os.environ["TRADE_RESULTS_LEDGER_PATH"] = str(path)
        try:
            revision, cutoff = ledger._history(path)
            visible = expected if cutoff is None else expected_report({
                ticket: row for ticket, row in rows.items() if datetime.fromisoformat(row["closed_at"]) > cutoff
            })
            report = ledger.report(None)
            actual = {month: (summary["count"], summary["net"])
                      for month, summary in report["comparison"] if summary["count"]}
            if actual != visible or (COLLECTION in files and report["collection"] is None):
                raise ValueError("restored report or collection does not match")
            if cutoff is not None:
                if not ledger.update_history(revision, reset=False):
                    raise ValueError("restored history could not be shown")
                full_report = ledger.report(None)
                full = {month: (summary["count"], summary["net"])
                        for month, summary in full_report["comparison"] if summary["count"]}
                if full != expected:
                    raise ValueError("restored full-history report does not match")
            verify_write(rows)
        finally:
            if previous is None:
                del os.environ["TRADE_RESULTS_LEDGER_PATH"]
            else:
                os.environ["TRADE_RESULTS_LEDGER_PATH"] = previous
    return len(rows), len(expected), COLLECTION in files


def verify_write(rows):
    ticket = next(str(number) for number in range(1, len(rows) + 2) if str(number) not in rows)
    symbols = {row["symbol"] for row in rows.values()}
    symbol = next(f"RESTORE_TEST_{number}" for number in range(len(symbols) + 1)
                  if f"RESTORE_TEST_{number}" not in symbols)
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(ledger.FIELDS)
    currency = next(iter(rows.values()), {}).get("currency", "USD")
    writer.writerow([ticket, symbol, "BUY", "2000-01-01 00:00:00",
                     "2000-01-01 00:00:01", "1", "0", "0", currency])
    # Exercise the writer at the cap by first freeing one row in the scratch copy.
    path = ledger._path()
    original = rows
    if len(rows) == ledger.MAX_TRADES:
        original = dict(list(rows.items())[1:])
        ledger._write(path, original)
    result = ledger.import_trades(out.getvalue().encode(), "+00:00")
    report = ledger.report(None, datetime(2000, 1, 1).date(), symbol=symbol)
    if (result != {"imported": 1, "total": min(len(rows) + 1, ledger.MAX_TRADES)}
            or not any(trade["ticket"] == ticket for trade in report["details"])):
        raise ValueError("restored ledger write did not round trip")
    if any("review" in row for row in original.values()):
        restored = ledger._read(path)
        if any(restored.get(ticket) != row for ticket, row in original.items()):
            raise ValueError("restored trade reviews did not round trip")


def capture(directory, output):
    if output.parent.resolve().is_relative_to(directory.resolve()):
        raise ValueError("keep the snapshot outside the source directory")
    path = directory / LEDGER
    # The same writer lock covers the ledger and its collection and history state.
    with open_regular(path.with_suffix(".lock")) as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        files = {LEDGER: read_limited(path, MAX_FILE_BYTES)}
        for name, limit in ((COLLECTION, MAX_FILE_BYTES), (HISTORY, MAX_HISTORY_BYTES)):
            try:
                files[name] = read_limited(directory / name, limit)
            except FileNotFoundError:
                pass
    snapshot = {"version": 1, "files": {
        name: {"sha256": checksum(data), "text": data.decode("utf-8")}
        for name, data in files.items()
    }}
    payload = json.dumps(snapshot, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_SNAPSHOT_BYTES:
        raise ValueError("snapshot exceeds limit")
    # Publish only a validated, complete snapshot and never replace an existing file.
    result = rehearse(files)
    with tempfile.NamedTemporaryFile(dir=output.parent) as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
        os.link(stream.name, output)
        descriptor = os.open(output.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return result


def verify(snapshot):
    document = json.loads(read_limited(snapshot, MAX_SNAPSHOT_BYTES))
    if set(document) != {"version", "files"} or type(document["version"]) is not int or document["version"] != 1:
        raise ValueError("unsupported snapshot")
    entries = document["files"]
    if not isinstance(entries, dict) or LEDGER not in entries or set(entries) - set(FILES):
        raise ValueError("unexpected snapshot entries")
    files = {}
    for name, entry in entries.items():
        if set(entry) != {"sha256", "text"}:
            raise ValueError("invalid snapshot entry")
        data = entry["text"].encode("utf-8")
        limit = MAX_HISTORY_BYTES if name == HISTORY else MAX_FILE_BYTES
        if len(data) > limit or checksum(data) != entry["sha256"]:
            raise ValueError("snapshot checksum mismatch")
        files[name] = data
    return rehearse(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    snapshot = sub.add_parser("snapshot")
    snapshot.add_argument("source", type=Path)
    snapshot.add_argument("snapshot", type=Path)
    sub.add_parser("verify").add_argument("snapshot", type=Path)
    args = parser.parse_args()
    try:
        count, months, collection = (
            capture(args.source, args.snapshot) if args.command == "snapshot" else verify(args.snapshot)
        )
    except (AttributeError, OSError, ValueError, TypeError, KeyError, ArithmeticError):
        print("trade_results_recovery=FAIL", file=sys.stderr)
        return 1
    print(f"trade_results_recovery=PASS trades={count} months={months} collection={int(collection)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
