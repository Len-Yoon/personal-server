"""Single-account closed-trade ledger for MT4 reporting."""
import csv
import fcntl
import hmac
import io
import json
import os
import re
import tempfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from app.services.ha_backend import runtime

MAX_BYTES = 1024 * 1024
MAX_BATCH = 10000
MAX_TRADES = 50000
FIELDS = ("ticket", "symbol", "side", "opened_at", "closed_at", "profit", "commission", "swap", "currency")
MONEY = ("profit", "commission", "swap")
IDENTITY = ("symbol", "side", "opened_at", "closed_at", "currency")
KST = timezone(timedelta(hours=9))


def enabled():
    return _configured_token() is not None and runtime() is None


def token_valid(header):
    token = _configured_token()
    return token is not None and hmac.compare_digest(header.encode(), b"Bearer " + token.encode())


def _configured_token():
    token = os.getenv("MT4_IMPORT_TOKEN", "")
    return token if re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token) else None


def server_offset(value):
    match = re.fullmatch(r"([+-])([0-9]{2}):([0-9]{2})", value)
    if not match:
        raise ValueError("브로커 시간대 오프셋을 확인해주세요.")
    sign, hours, minutes = match.groups()
    offset = int(hours) * 60 + int(minutes)
    if int(minutes) >= 60 or offset > 14 * 60:
        raise ValueError("브로커 시간대 오프셋을 확인해주세요.")
    return timezone(timedelta(minutes=offset if sign == "+" else -offset))


def _time(value, tz):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value):
        raise ValueError("거래 시각 형식을 확인해주세요.")
    if not 2000 <= int(value[:4]) <= 2199:
        raise ValueError("거래 연도를 확인해주세요.")
    return datetime.fromisoformat(value).replace(tzinfo=tz).astimezone(timezone.utc)


def parse(data, offset):
    tz = server_offset(offset)
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(next(reader, ())) != FIELDS:
        raise ValueError("MT4 거래 CSV 열을 확인해주세요.")
    rows = {}
    currency = None
    for raw in reader:
        if len(raw) != len(FIELDS) or len(rows) == MAX_BATCH:
            raise ValueError("한 번에 전송할 수 있는 거래 범위를 확인해주세요.")
        row = dict(zip(FIELDS, raw))
        ticket = row["ticket"]
        if not re.fullmatch(r"[1-9][0-9]{0,9}", ticket) or ticket in rows:
            raise ValueError("거래 번호가 올바르지 않거나 중복됩니다.")
        if not re.fullmatch(r"[A-Za-z0-9_.+/#-]{1,40}", row["symbol"]) or row["side"] not in {"BUY", "SELL"}:
            raise ValueError("종목과 거래 방향을 확인해주세요.")
        if not re.fullmatch(r"[A-Z0-9]{2,8}", row["currency"]) or currency not in (None, row["currency"]):
            raise ValueError("한 계좌의 거래 통화만 가져올 수 있습니다.")
        currency = row["currency"]
        if any(not re.fullmatch(r"-?[0-9]{1,12}(?:\.[0-9]{1,8})?", row[key]) for key in MONEY):
            raise ValueError("손익·수수료·스왑 금액을 확인해주세요.")
        opened, closed = (_time(row[key], tz) for key in ("opened_at", "closed_at"))
        if closed < opened:
            raise ValueError("거래의 진입·청산 순서를 확인해주세요.")
        for field in MONEY:
            amount = Decimal(row[field])
            row[field] = format(amount.normalize(), "f") if amount else "0"
        row.update(opened_at=opened.isoformat(), closed_at=closed.isoformat())
        rows[ticket] = row
    return rows


def _path():
    default = "/var/lib/portal/mt4-closed-trades.json"
    if os.getenv("APP_ENV") in {"development", "test"}:
        return Path(os.getenv("MT4_LEDGER_PATH", default))
    return Path(default)


def _read(path):
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return {}


def import_trades(data, offset):
    rows = parse(data, offset)
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        trades = _read(path)
        if rows and trades and next(iter(rows.values()))["currency"] != next(iter(trades.values()))["currency"]:
            raise ValueError("기존 거래와 통화가 다릅니다.")
        for ticket, trade in rows.items():
            if ticket in trades and any(trade[key] != trades[ticket][key] for key in IDENTITY):
                raise ValueError("기존 거래 번호의 시각이나 거래 정보가 다릅니다.")
        trades.update(rows)
        if len(trades) > MAX_TRADES:
            raise ValueError("거래 원장 최대 보관 건수를 초과했습니다.")
        if rows:
            temp = None
            try:
                with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mt4-", delete=False, mode="w", encoding="utf-8") as output:
                    temp = Path(output.name)
                    json.dump(trades, output, separators=(",", ":"))
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temp, path)
                descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
        return {"imported": len(rows), "total": len(trades)}


def report(selected: date | None):
    trades = _read(_path()) if enabled() else {}
    daily = defaultdict(lambda: {"count": 0, "net": Decimal(0)})
    details = []
    for trade in trades.values():
        closed = datetime.fromisoformat(trade["closed_at"]).astimezone(KST)
        day = closed.date()
        net = sum((Decimal(trade[key]) for key in MONEY), Decimal(0))
        daily[day]["count"] += 1
        daily[day]["net"] += net
        if selected is None or selected == day:
            details.append({**trade, "closed_kst": closed, "net": net})
    days = sorted(daily, reverse=True)
    selected = selected or (days[0] if days else None)
    details = [item for item in details if item["closed_kst"].date() == selected]
    details.sort(key=lambda item: (item["closed_kst"], int(item["ticket"])), reverse=True)
    return {
        "daily": [(day, daily[day]) for day in days[:31]], "selected": selected,
        "details": details[:200], "detail_count": len(details),
        "selected_summary": daily.get(selected), "currency": next(iter(trades.values()), {}).get("currency", ""),
    }
