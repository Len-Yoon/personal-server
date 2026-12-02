"""Extract closed market orders from an English MetaTrader 4 detailed report."""

import codecs
import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from html.parser import HTMLParser


MAX_BYTES = 1024 * 1024
MAX_TRADES = 10_000
CSV_FIELDS = ("ticket", "symbol", "side", "opened_at", "closed_at", "profit", "commission", "swap", "currency")
HEADER = (
    {"ticket"}, {"open time"}, {"type"}, {"size", "lots"}, {"item", "symbol"},
    {"price"}, {"s/l"}, {"t/p"}, {"close time"}, {"price"},
    {"commission"}, {"taxes"}, {"swap"}, {"profit"},
)
CLOSED = "closed transactions"
NEXT_SECTIONS = {"open trades", "working orders", "summary", "details"}
NON_MARKET = {"balance", "credit", "deposit", "withdrawal", "buy limit", "sell limit", "buy stop", "sell stop"}
TICKET = re.compile(r"[1-9][0-9]{0,9}")
SYMBOL = re.compile(r"[A-Za-z0-9_.+/#-]{1,40}")
WALL_TIME = re.compile(r"([0-9]{4})\.([0-9]{2})\.([0-9]{2}) ([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?")
MONEY = re.compile(r"-?(?:[0-9]{1,12}|[0-9]{1,3}(?: [0-9]{3}){1,3})(?:\.[0-9]{1,8})?")
UNSUPPORTED = "지원하는 영문 MT4 상세 보고서의 종료 거래 표를 확인해주세요."


@dataclass
class _Table:
    rows: list = field(default_factory=list)
    row: list | None = None
    cell: list | None = None

    def finish_cell(self):
        if self.cell is not None:
            span, *parts = self.cell
            self.row.append((" ".join("".join(parts).split()), span))
            self.cell = None

    def finish_row(self):
        self.finish_cell()
        if self.row is not None:
            self.rows.append(self.row)
            self.row = None


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = []
        self.tables = []
        self.ignored = None
        self.header_text = []

    def handle_starttag(self, tag, attrs):
        if self.ignored is not None:
            return
        if tag in {"script", "style"}:
            self.ignored = tag
        elif tag == "table":
            if len(self.active) == 16:
                raise ValueError(UNSUPPORTED)
            self.active.append(_Table())
        elif self.active:
            table = self.active[-1]
            if tag == "tr":
                table.finish_row()
                table.row = []
            elif tag in {"td", "th"} and table.row is not None:
                table.finish_cell()
                span = any(key in {"colspan", "rowspan"} and value != "1" for key, value in attrs)
                table.cell = [span]
            elif tag == "br" and table.cell is not None:
                table.cell.append(" ")

    def handle_endtag(self, tag):
        if self.ignored is not None:
            if tag == self.ignored:
                self.ignored = None
        elif self.active:
            table = self.active[-1]
            if tag in {"td", "th"}:
                table.finish_cell()
            elif tag == "tr":
                table.finish_row()
            elif tag == "table":
                table.finish_row()
                self.tables.append(self.active.pop().rows)

    def handle_data(self, data):
        if self.ignored is not None:
            return
        if len(self.header_text) < 200 and not self.tables:
            self.header_text.append(data)
        if self.active and self.active[-1].cell is not None:
            self.active[-1].cell.append(data)


def _decode(data):
    try:
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return data.decode("utf-16")
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        declaration = re.search(
            rb"<meta\b[^>]*\bcharset\s*=\s*[\"']?([A-Za-z0-9_-]+)", data[:8192], re.IGNORECASE,
        )
        encoding = declaration[1].lower() if declaration else None
        allowed = {b"windows-1252": "cp1252", b"cp1252": "cp1252", b"windows-949": "cp949", b"euc-kr": "euc-kr"}
        if encoding in allowed:
            try:
                return data.decode(allowed[encoding])
            except UnicodeDecodeError:
                pass
        raise ValueError("MT4 보고서의 문자 인코딩을 확인해주세요.") from None


def _section(row):
    populated = [value for value, _ in row if value]
    return populated[0].casefold().rstrip(": ") if len(populated) == 1 else None


def _closed_rows(data, expected_account):
    parser = _Tables()
    parser.feed(_decode(data))
    parser.close()
    if expected_account is not None:
        accounts = re.findall(r"\bAccount\s*:\s*([0-9]+)\b", " ".join(parser.header_text), re.IGNORECASE)
        if accounts != [expected_account]:
            raise ValueError("대상 MT4 계좌의 보고서인지 확인해주세요.")
    candidates = [(table, index) for table in parser.tables for index, row in enumerate(table) if _section(row) == CLOSED]
    if parser.active or parser.ignored or len(candidates) != 1:
        raise ValueError(UNSUPPORTED)
    table, start = candidates[0]
    rows = (row for row in table[start + 1:] if any(value for value, _ in row))
    header = next(rows, ())
    labels = [value.casefold().replace(" / ", "/") for value, _ in header]
    if (len(labels) not in {len(HEADER), len(HEADER) + 1}
            or any(span for _, span in header)
            or not all(value in accepted for value, accepted in zip(labels, HEADER))
            or (len(labels) > len(HEADER) and labels[-1] not in {"comment", "comments"})):
        raise ValueError(UNSUPPORTED)
    for row in rows:
        if _section(row) in NEXT_SECTIONS:
            break
        yield row, len(labels)


def _time(value):
    parts = WALL_TIME.fullmatch(value)
    if not parts or not 2000 <= int(parts[1]) <= 2199:
        raise ValueError("MT4 보고서의 거래 시각 형식을 확인해주세요.")
    try:
        return datetime(*(int(part or "0") for part in parts.groups()))
    except ValueError:
        raise ValueError("MT4 보고서에 잘못된 거래 시각이 있습니다.") from None


def _money(value):
    if not MONEY.fullmatch(value):
        raise ValueError("MT4 보고서의 손익·수수료·세금·스왑 금액을 확인해주세요.")
    return value.replace(" ", "")


def report_to_csv(data: bytes, currency: str, expected_account: str | None = None) -> bytes:
    """Return only closed buy/sell rows, with broker wall time preserved."""
    if not 0 < len(data) <= MAX_BYTES:
        raise ValueError("MT4 HTML 보고서는 1 MiB 이하여야 합니다.")
    if not re.fullmatch(r"[A-Z0-9]{2,8}", currency):
        raise ValueError("MT4 계좌의 통화 코드를 입력해주세요.")

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(CSV_FIELDS)
    tickets = set()
    for row, width in _closed_rows(data, expected_account):
        values = [value for value, _ in row]
        kind = values[2].casefold() if len(values) >= 3 else ""
        if kind in NON_MARKET:
            continue
        if kind not in {"buy", "sell"}:
            # Standard footer rows compress the empty columns preceding totals.
            if ((not values[0] and row[0][1]) or _section(row) in {"no transactions", "no closed transactions"}
                    or any(span and value.casefold().rstrip(": ") in {"closed p/l", "closed trade p/l"}
                           for value, span in row)):
                continue
            raise ValueError(UNSUPPORTED)
        if len(values) != width or any(span for _, span in row):
            raise ValueError(UNSUPPORTED)
        ticket, symbol = values[0], values[4]
        if (len(tickets) == MAX_TRADES or not TICKET.fullmatch(ticket)
                or ticket in tickets or not SYMBOL.fullmatch(symbol)):
            raise ValueError("MT4 보고서의 거래 번호·종목·거래 건수를 확인해주세요.")
        opened, closed = _time(values[1]), _time(values[8])
        if closed < opened:
            raise ValueError("MT4 보고서의 진입·청산 시각 순서를 확인해주세요.")
        commission, taxes, swap, profit = map(_money, values[10:14])
        if Decimal(taxes):
            raise ValueError("이 보고서에는 현재 가져오기에서 지원하지 않는 세금이 포함되어 있습니다.")
        writer.writerow((ticket, symbol, kind.upper(), opened.isoformat(sep=" "), closed.isoformat(sep=" "),
                         profit, commission, swap, currency))
        tickets.add(ticket)
    result = output.getvalue().encode("utf-8")
    if len(result) > MAX_BYTES:
        raise ValueError("변환된 MT4 거래 CSV는 1 MiB 이하여야 합니다.")
    return result
