"""Single-account closed-trade ledger for MT4 reporting."""
import csv
import fcntl
import hashlib
import io
import json
import logging
import os
import re
import stat
import tempfile
from calendar import monthrange
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4


MAX_BYTES = 1024 * 1024
MAX_BATCH = 10000
MAX_TRADES = 50000
MAX_REVIEW_NOTE = 500
# Keep annotations within the existing 32 MiB backup file limit even at MAX_TRADES.
# Canonical MT4 rows consume less than 16 MiB before the optional review fields.
MAX_REVIEW_BYTES = 16 * 1024 * 1024
REVIEW_TAGS = {
    "as-planned": "계획대로",
    "chased-entry": "추격 진입",
    "early-exit": "조기 청산",
    "late-exit": "지연 청산",
}
MAX_REVIEW_TAGS = 2
FIELDS = ("ticket", "symbol", "side", "opened_at", "closed_at", "profit", "commission", "swap", "currency")
MONEY = ("profit", "commission", "swap")
IDENTITY = ("symbol", "side", "opened_at", "closed_at", "currency")
KST = timezone(timedelta(hours=9))
LOGGER = logging.getLogger(__name__)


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
    return Path(os.getenv("TRADE_RESULTS_LEDGER_PATH", "/data/trade-results/closed-trades.json"))


def _read(path):
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream)
    except FileNotFoundError:
        return {}


def _write(path, value):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mt4-", delete=False,
                                         mode="w", encoding="utf-8") as output:
            temp = Path(output.name)
            json.dump(value, output, separators=(",", ":"), ensure_ascii=False)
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


def parse_source_timestamp(value):
    if value is None:
        return None
    if not re.fullmatch(r"[0-9]{1,10}", value):
        raise ValueError("원본 갱신 시각 형식을 확인해주세요.")
    stamp = datetime.fromtimestamp(int(value), timezone.utc)
    if stamp > datetime.now(timezone.utc) + timedelta(minutes=2):
        raise ValueError("원본 갱신 시각이 서버보다 앞서 있습니다.")
    return stamp


def _collection_status(path, now):
    try:
        status = _read(path.with_suffix(".collection.json"))
        last = datetime.fromisoformat(status["last_success"])
        count = status["new_count"]
        if last.tzinfo is None or type(count) is not int or count < 0 or last > now:
            return None
    except (OSError, KeyError, TypeError, ValueError):
        return None
    source = None
    if status.get("source_updated_at"):
        try:
            source = datetime.fromisoformat(status["source_updated_at"])
            if source.tzinfo is None:
                source = None
        except (TypeError, ValueError):
            source = None
    return {"last_success": last.astimezone(KST), "new_count": count,
            "source_updated_at": source.astimezone(KST) if source else None,
            "source_delayed": source is not None and now - source > timedelta(minutes=6),
            "delayed": now - last > timedelta(minutes=6)}


@contextmanager
def _writer_lock(path):
    lock_path = path.with_suffix(".lock")
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextmanager
def _reader_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor) as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        yield


def _history(path):
    try:
        with path.with_suffix(".history.json").open(encoding="utf-8") as stream:
            state = json.load(stream)
    except FileNotFoundError:
        return "initial", None
    if (not isinstance(state, dict) or set(state) != {"revision", "cutoff"}
            or not isinstance(state["revision"], str) or not re.fullmatch(r"[0-9a-f]{32}", state["revision"])):
        raise ValueError("invalid trade history state")
    cutoff = state["cutoff"]
    if cutoff is None:
        return state["revision"], None
    if not isinstance(cutoff, str):
        raise ValueError("invalid trade history cutoff")
    stamp = datetime.fromisoformat(cutoff)
    if stamp.utcoffset() != timedelta(0):
        raise ValueError("invalid trade history cutoff")
    return state["revision"], stamp


def _visible(trade, cutoff):
    return cutoff is None or datetime.fromisoformat(trade["closed_at"]) > cutoff


def _visible_ledger(path):
    with _reader_lock(path):
        _, cutoff = _history(path)
        trades = _read(path)
    visible = {ticket: trade for ticket, trade in trades.items() if _visible(trade, cutoff)}
    return visible, cutoff


def history_status():
    path = _path()
    with _reader_lock(path):
        revision, cutoff = _history(path)
        trades = _read(path)
    hidden = sum(not _visible(trade, cutoff) for trade in trades.values())
    return {"revision": revision, "cutoff": cutoff.astimezone(KST) if cutoff else None,
            "visible": len(trades) - hidden, "hidden": hidden}


def update_history(revision, *, reset):
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _writer_lock(path):
        current_revision, cutoff = _history(path)
        if revision != current_revision or (not reset and cutoff is None):
            return False
        stamp = datetime.now(timezone.utc).isoformat() if reset else None
        _write(path.with_suffix(".history.json"), {"revision": uuid4().hex, "cutoff": stamp})
    return True


def validate_review(note, tags):
    if (not isinstance(note, str) or len(note) > MAX_REVIEW_NOTE
            or re.search(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]", note)):
        raise ValueError("복기 메모는 500자 이내로 입력해주세요.")
    if (not isinstance(tags, list) or len(tags) > MAX_REVIEW_TAGS
            or any(not isinstance(tag, str) or tag not in REVIEW_TAGS for tag in tags)
            or len(set(tags)) != len(tags)):
        raise ValueError("복기 태그는 목록에서 최대 2개까지 선택해주세요.")


def _review_size(review):
    return len(json.dumps(review, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) + len(',"review":')


def get_trade(ticket):
    path = _path()
    with _reader_lock(path):
        _, cutoff = _history(path)
        trade = _read(path).get(ticket)
    return trade if trade is not None and _visible(trade, cutoff) else None


def review_revision(trade):
    if "review_revision" in trade:
        revision = trade["review_revision"]
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{32}", revision):
            raise ValueError("invalid trade review revision")
        return revision
    review = trade.get("review", {"note": "", "tags": []})
    return hashlib.sha256(json.dumps(review, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


class ReviewConflict(ValueError):
    pass


def save_review(ticket, note, tags, *, revision=None):
    note = note.replace("\r\n", "\n").replace("\r", "\n").strip()
    validate_review(note, tags)
    path = _path()
    if not path.exists():
        raise KeyError(ticket)
    with _writer_lock(path):
        trades = _read(path)
        trade = trades[ticket]
        _, cutoff = _history(path)
        if not _visible(trade, cutoff):
            raise KeyError(ticket)
        review = {"note": note, "tags": tags}
        current = trade.get("review", {"note": "", "tags": []})
        # A retry after a lost response is safe when the desired content is already stored.
        if revision is not None and revision != review_revision(trade) and review != current:
            raise ReviewConflict("다른 화면에서 복기가 변경됐습니다. 현재 내용과 비교한 뒤 다시 저장해주세요.")
        if review == current:
            return
        marker_bytes = len(',"review_revision":"') + 32 + 1
        review_bytes = (_review_size(review) if note or tags else 0) + marker_bytes + sum(
            (_review_size(row["review"]) if "review" in row else 0)
            + (marker_bytes if "review_revision" in row else 0)
            for other, row in trades.items() if other != ticket
        )
        if review_bytes > MAX_REVIEW_BYTES:
            raise ValueError("복기 메모 저장 한도에 도달했습니다.")
        if note or tags:
            trade["review"] = review
        else:
            trade.pop("review", None)
        trade["review_revision"] = uuid4().hex
        _write(path, trades)


def ready():
    """Check the existing source without creating locks, files, or directories."""
    path = _path()
    try:
        if not path.parent.is_dir() or not os.access(path.parent, os.R_OK | os.W_OK | os.X_OK):
            return False
        lock = path.with_suffix(".lock")
        try:
            descriptor = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            descriptor = None
        with os.fdopen(descriptor) if descriptor is not None else nullcontext() as stream:
            if stream is not None:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return False
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            for source, limit in ((path, 32 * 1024 * 1024),
                                  (path.with_suffix(".history.json"), 8192),
                                  (path.with_suffix(".collection.json"), 8192)):
                try:
                    metadata = source.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
                    return False
            _, cutoff = _history(path)
            trades = _read(path)
            if not isinstance(trades, dict) or len(trades) > MAX_TRADES:
                return False
            for ticket, trade in trades.items():
                if (not isinstance(trade, dict) or set(trade) - {"review", "review_revision"} != set(FIELDS)
                        or ticket != trade["ticket"] or not re.fullmatch(r"[1-9][0-9]{0,9}", ticket)
                        or any(not isinstance(trade[name], str) for name in FIELDS)
                        or not re.fullmatch(r"[A-Za-z0-9_.+/#-]{1,40}", trade["symbol"])
                        or trade["side"] not in {"BUY", "SELL"}
                        or not re.fullmatch(r"[A-Z0-9]{2,8}", trade["currency"])
                        or any(not re.fullmatch(r"-?[0-9]{1,12}(?:\.[0-9]{1,8})?", trade[name]) for name in MONEY)):
                    return False
                opened, closed = (datetime.fromisoformat(trade[name]) for name in ("opened_at", "closed_at"))
                if opened.tzinfo is None or closed.tzinfo is None or closed < opened or not _net(trade).is_finite():
                    return False
                if "review" in trade:
                    review = trade["review"]
                    if not isinstance(review, dict) or set(review) != {"note", "tags"}:
                        return False
                    validate_review(review["note"], review["tags"])
                review_revision(trade)
            collection = path.with_suffix(".collection.json")
            if collection.exists() and _collection_status(path, datetime.now(timezone.utc)) is None:
                return False
            # Restored snapshots can lack a lock. A writer always creates it before
            # touching data, so reject an unlocked read if the lock appeared meanwhile.
            return stream is not None or not lock.exists()
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        return False


def import_trades(data, offset, *, from_day=None, source_updated_at=None):
    rows = parse(data, offset)
    parsed_count = len(rows)
    if from_day is not None:
        rows = {
            ticket: row for ticket, row in rows.items()
            if datetime.fromisoformat(row["closed_at"]).astimezone(KST).date() >= from_day
        }
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _writer_lock(path):
        trades = _read(path)
        if rows and trades and next(iter(rows.values()))["currency"] != next(iter(trades.values()))["currency"]:
            raise ValueError("기존 거래와 통화가 다릅니다.")
        for ticket, trade in rows.items():
            if ticket in trades and any(trade[key] != trades[ticket][key] for key in IDENTITY):
                raise ValueError("기존 거래 번호의 시각이나 거래 정보가 다릅니다.")
            previous = trades.get(ticket, {})
            if "review" in previous:
                trade["review"] = previous["review"]
            if "review_revision" in previous:
                trade["review_revision"] = review_revision(previous)
        new_count = len(rows.keys() - trades.keys())
        trades.update(rows)
        if len(trades) > MAX_TRADES:
            raise ValueError("거래 원장 최대 보관 건수를 초과했습니다.")
        if rows:
            _write(path, trades)
        if from_day is not None:
            try:
                _write(path.with_suffix(".collection.json"), {
                    "last_success": datetime.now(timezone.utc).isoformat(),
                    "new_count": new_count,
                    "source_updated_at": source_updated_at.isoformat() if source_updated_at else None,
                })
            except OSError:
                LOGGER.warning("mt4_collection_status_write_failed")
        result = {"imported": len(rows), "total": len(trades)}
        if from_day is not None:
            result["skipped_before_cutoff"] = parsed_count - len(rows)
        return result


def _net(trade):
    return sum((Decimal(trade[key]) for key in MONEY), Decimal(0))


def _chronological(trade):
    return trade["closed_kst"], int(trade["ticket"])


def _summary(trades):
    count = len(trades)
    return {"count": count, "net": sum((trade["net"] for trade in trades), Decimal(0)),
            "win_rate": _win_rate(sum(trade["net"] > 0 for trade in trades), count)}


def _win_rate(wins, count):
    return round(Decimal(wins) * 100 / count, 1) if count else None


def _risk(trades):
    balance = peak = drawdown = Decimal(0)
    streak = longest = 0
    for trade in sorted(trades, key=_chronological):
        net = trade["net"]
        balance += net
        peak = max(peak, balance)
        drawdown = max(drawdown, peak - balance)
        streak = streak + 1 if net < 0 else 0
        longest = max(longest, streak)
    return {"drawdown": drawdown, "longest_loss": longest}


def _analytics(trades):
    symbols = defaultdict(list)
    directions = defaultdict(list)
    weekdays = defaultdict(list)
    hours = defaultdict(list)
    profits = []
    losses = []
    for trade in trades:
        net = trade["net"]
        symbols[trade["symbol"]].append(trade)
        directions[trade["side"]].append(trade)
        closed = trade["closed_kst"]
        weekdays[closed.weekday()].append(trade)
        hours[closed.hour].append(trade)
        if net > 0:
            profits.append(net)
        elif net < 0:
            losses.append(net)
    gross_profit = sum(profits, Decimal(0))
    gross_loss = sum(losses, Decimal(0))
    average_profit = gross_profit / len(profits) if profits else None
    average_loss = gross_loss / len(losses) if losses else None
    average_net = (gross_profit + gross_loss) / len(trades) if trades else None
    weekday_names = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")
    return {
        "symbols": [(name, _summary(symbols[name])) for name in sorted(symbols)],
        "directions": [(name, _summary(directions[name])) for name in ("BUY", "SELL") if name in directions],
        "weekdays": [(weekday_names[day], _summary(weekdays[day])) for day in sorted(weekdays)],
        "hours": [(f"{hour:02d}:00–{hour:02d}:59", _summary(hours[hour])) for hour in sorted(hours)],
        "average_profit": format(round(average_profit, 8).normalize(), "f") if average_profit is not None else None,
        "average_loss": format(round(average_loss, 8).normalize(), "f") if average_loss is not None else None,
        "payoff_ratio": round(average_profit / abs(average_loss), 2) if profits and losses else None,
        "profit_factor": round(gross_profit / abs(gross_loss), 2) if losses else None,
        "average_net": format(round(average_net, 8).normalize(), "f") if average_net is not None else None,
        **_risk(trades),
    }


def _csv_text(value):
    # Keep imported symbols and user-written notes as spreadsheet text.
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


def monthly_csv(month: date, *, include_review: bool = False):
    csv_file = io.StringIO(newline="")
    writer = csv.writer(csv_file)
    columns = ["티켓", "종목", "방향", "진입 시각 (KST)", "청산 시각 (KST)",
               "거래 손익", "수수료", "스왑", "순손익", "통화"]
    if include_review:
        columns.extend(("복기 메모", "복기 태그"))
    writer.writerow(columns)
    month = month.replace(day=1)
    items = []
    trades, _ = _visible_ledger(_path())
    for trade in trades.values():
        closed = datetime.fromisoformat(trade["closed_at"]).astimezone(KST)
        if closed.date().replace(day=1) == month:
            items.append({**trade, "closed_kst": closed})
    for trade in sorted(items, key=_chronological):
        opened = datetime.fromisoformat(trade["opened_at"]).astimezone(KST)
        row = [trade["ticket"], _csv_text(trade["symbol"]), trade["side"],
               opened.isoformat(sep=" "), trade["closed_kst"].isoformat(sep=" "),
               *(trade[key] for key in MONEY), format(_net(trade), "f"), trade["currency"]]
        if include_review:
            review = trade.get("review", {})
            row.extend((_csv_text(review.get("note", "")),
                        " · ".join(REVIEW_TAGS[tag] for tag in review.get("tags", ()))))
        writer.writerow(row)
    return csv_file.getvalue().encode("utf-8-sig")


def report(selected: date | None, month: date | None = None, *, symbol=None, side=None, tag=None):
    now = datetime.now(KST)
    path = _path()
    collection = _collection_status(path, now)
    trades, cutoff = _visible_ledger(path)
    current_month = now.date().replace(day=1)
    month = (month or selected or current_month).replace(day=1)
    daily = defaultdict(lambda: {"count": 0, "net": Decimal(0), "wins": 0})
    details = []
    trades_by_month = defaultdict(list)
    filtered = bool(symbol or side or tag)
    for trade in trades.values():
        closed = datetime.fromisoformat(trade["closed_at"]).astimezone(KST)
        day = closed.date()
        net = _net(trade)
        daily[day]["count"] += 1
        daily[day]["net"] += net
        daily[day]["wins"] += int(net > 0)
        trade_month = day.replace(day=1)
        item = {**trade, "closed_kst": closed, "net": net}
        trades_by_month[trade_month].append(item)
        matches_period = day == selected or (selected is None and trade_month == month)
        matches_symbol = symbol is None or trade["symbol"] == symbol
        matches_side = side is None or trade["side"] == side
        matches_tag = tag is None or tag in trade.get("review", {}).get("tags", ())
        if matches_period and matches_symbol and matches_side and matches_tag:
            details.append(item)
    days = sorted(daily, reverse=True)
    months = sorted({current_month, month, *(day.replace(day=1) for day in days)}, reverse=True)
    month_days = [month.replace(day=number) for number in range(1, monthrange(month.year, month.month)[1] + 1)]
    through = max(now.date(), next((day for day in reversed(month_days) if day in daily), month))
    cumulative = Decimal(0)
    count = wins = 0
    calendar = []
    for day in month_days:
        summary = daily.get(day)
        if summary:
            count += summary["count"]
            wins += summary["wins"]
            cumulative += summary["net"]
        calendar.append({"day": day, "summary": summary, "cumulative": cumulative if day <= through else None})
    if selected is None and not filtered:
        selected = next((item["day"] for item in reversed(calendar) if item["summary"]), None)
    if selected:
        details = [item for item in details if item["closed_kst"].date() == selected]
    details.sort(key=_chronological, reverse=True)
    analytics = _analytics(trades_by_month[month])
    comparison = []
    for available in months:
        items = trades_by_month[available]
        summary = _summary(items)
        summary["drawdown"] = analytics["drawdown"] if available == month else _risk(items)["drawdown"]
        comparison.append((available, summary))
    return {
        "daily": [(day, daily[day]) for day in days[:31]], "selected": selected,
        "details": details[:200], "detail_count": len(details),
        "selected_summary": _summary(details) if details else None, "currency": next(iter(trades.values()), {}).get("currency", ""),
        "month": month, "months": months, "calendar": calendar, "monthly_count": count, "monthly_net": cumulative,
        "win_rate": _win_rate(wins, count), "analytics": analytics, "comparison": comparison,
        "collection": collection, "symbol": symbol, "side": side, "tag": tag,
        "history_cutoff": cutoff.astimezone(KST) if cutoff else None,
    }
