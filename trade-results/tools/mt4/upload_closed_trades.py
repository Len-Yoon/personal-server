#!/usr/bin/env python3
"""Upload an MT4 closed-trade CSV snapshot with explicit broker time settings."""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


FIELDS = ("ticket", "symbol", "side", "opened_at", "closed_at", "profit", "commission", "swap", "currency")
MAX_BYTES = 1024 * 1024
MAX_ROWS = 10_000
MAX_RESPONSE_BYTES = 4096
WALL_TIME_PATTERN = r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}"


class UploadError(ValueError):
    """Fixed error messages safe for terminal and scheduler logs."""


class RetryableUploadError(UploadError):
    """The next scheduled poll may succeed without operator changes."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def importer_url(origin):
    if not origin.isascii() or re.search(r"[\s\x00-\x1f\x7f\\]", origin):
        raise UploadError("Invalid trade-results origin.")
    try:
        parts = urlsplit(origin)
        hostname, port = parts.hostname, parts.port
    except ValueError:
        raise UploadError("Invalid trade-results origin.") from None
    if (not hostname or parts.username is not None or parts.password is not None
            or parts.path not in {"", "/"} or "?" in origin or "#" in origin or port == 0):
        raise UploadError("Use a trade-results origin without credentials, path, query, or fragment.")
    if parts.scheme == "http":
        try:
            loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise UploadError("HTTP is allowed only for a loopback IP address.")
    elif parts.scheme != "https":
        raise UploadError("Use HTTPS for the trade-results origin.")
    return f"{parts.scheme}://{parts.netloc}/trades/import"


def snapshot_with_metadata(path):
    if path.suffix.lower() != ".csv":
        raise UploadError("Use the published CSV snapshot.")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with open(path, "rb", opener=lambda name, _: os.open(name, flags)) as source:
            before = os.fstat(source.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
                raise RetryableUploadError("Snapshot must be a regular file of at most 1 MiB.")
            payload = source.read(MAX_BYTES + 1)
            after = os.fstat(source.fileno())
    except OSError:
        raise RetryableUploadError("Unable to read the published CSV snapshot.") from None
    if (len(payload) > MAX_BYTES or len(payload) != before.st_size or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns or not payload.endswith(b"\n")):
        raise RetryableUploadError("Snapshot is incomplete or changed while reading.")
    try:
        rows = csv.reader(io.StringIO(payload.decode("utf-8"), newline=""), strict=True)
        if tuple(next(rows, ())) != FIELDS:
            raise RetryableUploadError("Snapshot CSV header does not match the MT4 format.")
        count = 0
        for count, row in enumerate(rows, start=1):
            if count > MAX_ROWS or len(row) != len(FIELDS):
                raise RetryableUploadError("Snapshot has an invalid row or more than 10,000 rows.")
    except (UnicodeError, csv.Error):
        raise RetryableUploadError("Snapshot is not valid UTF-8 CSV.") from None
    return payload, count, after.st_mtime_ns // 1_000_000_000


def csv_snapshot(path):
    payload, count, _ = snapshot_with_metadata(path)
    return payload, count


def validate_credentials(offset, token, account):
    if not re.fullmatch(r"[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00)", offset, flags=re.ASCII):
        raise UploadError("Use a broker UTC offset such as +02:00 or -05:00.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise UploadError("Set a valid MT4_IMPORT_TOKEN in the uploader environment.")
    if not re.fullmatch(r"[1-9][0-9]{0,18}", account):
        raise UploadError("Set the MT4 account number using ASCII digits.")


def broker_timezone(name):
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise UploadError("Use an available IANA timezone matching the broker's historical clock.") from None


def broker_time_to_utc(value, zone):
    try:
        if not re.fullmatch(WALL_TIME_PATTERN, value):
            raise ValueError
        wall = datetime.fromisoformat(value)
        candidates = set()
        for fold in (0, 1):
            utc = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
            if utc.astimezone(zone).replace(tzinfo=None) == wall:
                candidates.add(utc)
    except (OverflowError, ValueError):
        raise RetryableUploadError("Snapshot contains an invalid broker timestamp.") from None
    if len(candidates) != 1:
        raise RetryableUploadError("Broker timestamp is ambiguous or nonexistent in the configured timezone.")
    return candidates.pop().replace(tzinfo=None).isoformat(sep=" ")


def utc_snapshot(payload, zone):
    """Convert a validated snapshot to UTC using each timestamp's own offset."""
    rows = csv.reader(io.StringIO(payload.decode("utf-8"), newline=""), strict=True)
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n" if payload.endswith(b"\r\n") else "\n")
    writer.writerow(next(rows))
    for row in rows:
        row[3] = broker_time_to_utc(row[3], zone)
        row[4] = broker_time_to_utc(row[4], zone)
        writer.writerow(row)
    result = output.getvalue().encode("utf-8")
    if len(result) > MAX_BYTES:
        raise RetryableUploadError("Converted snapshot exceeds the 1 MiB upload limit.")
    return result


def upload(url, payload, offset, token, account, count, *, source_updated_at=None):
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "text/csv; charset=utf-8",
        "X-MT4-Account": account,
        "X-MT4-Server-Offset": offset,
        "Accept": "application/json",
    }
    if source_updated_at is not None:
        headers["X-MT4-Source-Updated-At"] = str(source_updated_at)
    request = Request(url, data=payload, headers=headers, method="POST")
    try:
        # Do not forward the bearer credential through environmental proxy or redirect settings.
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=20) as response:
            content = response.read(MAX_RESPONSE_BYTES + 1)
            if response.status != 200 or len(content) > MAX_RESPONSE_BYTES:
                raise RetryableUploadError("Unexpected trade-results response.")
            result = json.loads(content)
    except HTTPError as error:
        error.close()
        failure = RetryableUploadError if error.code in {408, 425, 429} or error.code >= 500 else UploadError
        raise failure(f"Trade-results service rejected the upload (HTTP {error.code}).") from None
    except (OSError, json.JSONDecodeError, UnicodeError, RecursionError):
        raise RetryableUploadError("The upload did not complete or returned invalid data.") from None
    skipped = result.get("skipped_before_cutoff", 0) if isinstance(result, dict) else None
    if (not isinstance(result, dict) or type(result.get("imported")) is not int
            or type(result.get("total")) is not int or type(skipped) is not int
            or min(result["imported"], skipped) < 0 or result["imported"] + skipped != count
            or result["total"] < result["imported"]):
        raise UploadError("The trade-results service did not confirm the submitted trades.")
    return result["imported"], result["total"], skipped


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", required=True, type=Path, help="published MT4 CSV snapshot")
    parser.add_argument("--results-url", "--portal-url", required=True, help="trade-results service origin")
    parser.add_argument("--account", required=True, help="same MT4 account number configured in the exporter")
    time_settings = parser.add_mutually_exclusive_group(required=True)
    time_settings.add_argument("--server-offset", help="fixed broker UTC offset; use = for negative offsets")
    time_settings.add_argument("--broker-timezone", help="verified historical IANA timezone of the broker clock")
    parser.add_argument("--interval", type=int, metavar="30..3600",
                        help="repeat at this interval in seconds")
    args = parser.parse_args(argv)
    if args.interval is not None and not 30 <= args.interval <= 3600:
        parser.error("--interval must be from 30 to 3600 seconds")
    token = os.environ.get("MT4_IMPORT_TOKEN", "")
    try:
        url = importer_url(args.results_url)
        zone = broker_timezone(args.broker_timezone) if args.broker_timezone is not None else None
        offset = "+00:00" if zone is not None else args.server_offset
        validate_credentials(offset, token, args.account)
        last_uploaded = None
        while True:
            try:
                payload, count, source_updated_at = snapshot_with_metadata(args.csv)
                snapshot = hashlib.sha256(payload).digest(), source_updated_at
                if snapshot != last_uploaded:
                    if zone is not None:
                        payload = utc_snapshot(payload, zone)
                    imported, total, skipped = upload(url, payload, offset, token, args.account, count,
                                                       source_updated_at=source_updated_at)
                    print(f"imported={imported} total={total} skipped_before_cutoff={skipped}", flush=True)
                    last_uploaded = snapshot
            except RetryableUploadError as error:
                if args.interval is None:
                    raise
                print(error, file=sys.stderr, flush=True)
            if args.interval is None:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 130
    except UploadError as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
