import csv
import hmac
import os
import re
from datetime import date, datetime
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI, HTTPException, Path as RoutePath, Query, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.datastructures import URL
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from app import auth, ledger, report_parser

app = FastAPI(title="자동매매 결과지", docs_url=None, redoc_url=None, openapi_url=None)
AUTO_IMPORT_FROM = date(2026, 12, 1)
ACCOUNT = r"[1-9][0-9]{0,18}"
SymbolFilter = Annotated[str | None, Query(pattern=r"^[A-Za-z0-9_.+/#-]{1,40}$")]
SideFilter = Literal["BUY", "SELL"] | None
TagFilter = Annotated[str | None, Query(pattern=r"^(?:" + "|".join(ledger.REVIEW_TAGS) + r")?$")]
Ticket = Annotated[str, RoutePath(pattern=r"^[1-9][0-9]{0,9}$")]
directory = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=directory / "templates")
app.mount("/static", StaticFiles(directory=directory / "static"), name="static")


def _configured_password() -> str:
    password = os.getenv("TRADE_RESULTS_PASSWORD", "")
    if not re.fullmatch(r"[!-~]{1,128}", password) or not os.getenv("TRADE_RESULTS_ORIGIN"):
        raise HTTPException(503, "거래 결과지 인증 설정이 필요합니다.")
    if not re.fullmatch(ACCOUNT, os.getenv("TRADE_RESULTS_ACCOUNT", "")):
        raise HTTPException(503, "거래 결과지 인증 설정이 필요합니다.")
    return password


def _has_session(request: Request) -> bool:
    return auth.valid(request.cookies.get(auth.COOKIE, ""), _configured_password())


def require_access(request: Request) -> None:
    if not _has_session(request):
        raise HTTPException(401, "거래 결과지 로그인이 필요합니다.")


def _require_same_origin(request: Request) -> None:
    origin = os.getenv("TRADE_RESULTS_ORIGIN")
    if not origin or request.headers.get("origin") != origin:
        raise HTTPException(403, "거래 결과지에서 다시 시도해주세요.")


def _login_client(request: Request) -> str:
    # The public Cloudflare Tunnel supplies the visitor IP. Local requests use the peer.
    try:
        return str(ip_address(request.headers.get("cf-connecting-ip", "")))
    except ValueError:
        return request.client.host if request.client else ""


def _journal_filters(day: date | None = None, month: date | None = None, symbol: SymbolFilter = None,
                     side: SideFilter = None, tag: TagFilter = None):
    return {key: value for key, value in {
        "day": day, "month": month, "symbol": symbol, "side": side, "tag": tag,
    }.items() if value}


JournalFilters = Annotated[dict, Depends(_journal_filters)]


def _report_location(path: str, filters: dict) -> str:
    return str(URL(path).include_query_params(**filters))


def _login_page(request: Request, filters: dict, error: str = "", status: int = 200, review_ticket=None):
    login_filters = {**filters, **({"review_ticket": review_ticket} if review_ticket else {})}
    return templates.TemplateResponse(request=request, name="login.html", context={
        "action": _report_location("/auth/login", login_filters), "error": error,
    }, status_code=status)


def _review_path(ticket: str) -> str:
    return str(app.url_path_for("review_trade", ticket=int(ticket)))


def _after_login(filters, review_ticket):
    path = _review_path(review_ticket) if review_ticket else "/"
    return _report_location(path, filters)


@app.get("/auth/login")
def login_page(request: Request, filters: JournalFilters,
               review_ticket: Annotated[str | None, Query(pattern=r"^[1-9][0-9]{0,9}$")] = None):
    if _has_session(request):
        return RedirectResponse(_after_login(filters, review_ticket), status_code=303)
    return _login_page(request, filters, review_ticket=review_ticket)


@app.post("/auth/login")
async def login(request: Request, filters: JournalFilters,
                review_ticket: Annotated[str | None, Query(pattern=r"^[1-9][0-9]{0,9}$")] = None):
    _require_same_origin(request)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        raise HTTPException(415)
    content = await _read_upload(request, max_bytes=2048)
    try:
        form = parse_qs(content.decode("ascii"), max_num_fields=1, errors="strict")
    except (UnicodeError, ValueError):
        raise HTTPException(400, "비밀번호 입력 형식을 확인해주세요.") from None
    token, status = auth.login(_login_client(request), form.get("password", [""])[0], _configured_password())
    if not token:
        error = ("잠시 후 다시 시도해주세요." if status == 429 else "비밀번호가 올바르지 않습니다.")
        return _login_page(request, filters, error, status, review_ticket)
    auth.logout(request.cookies.get(auth.COOKIE, ""))
    response = RedirectResponse(_after_login(filters, review_ticket), status_code=303)
    response.set_cookie(auth.COOKIE, token, max_age=auth.SESSION_AGE, httponly=True,
                        secure=True, samesite="lax")
    return response


@app.post("/auth/logout")
def logout(request: Request):
    _require_same_origin(request)
    auth.logout(request.cookies.get(auth.COOKIE, ""))
    response = RedirectResponse("/auth/login", status_code=303)
    response.delete_cookie(auth.COOKIE, secure=True, httponly=True, samesite="lax")
    return response


@app.middleware("http")
async def private_headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    # Same-origin form POSTs need the browser to preserve Origin for CSRF checks.
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/health")
def health():
    return {"service": "trade-results", "status": "ok"}


@app.get("/ready")
def ready():
    is_ready = ledger.ready()
    return JSONResponse({"service": "trade-results", "status": "ready" if is_ready else "not_ready"},
                        status_code=200 if is_ready else 503)


@app.get("/")
def home(request: Request, filters: JournalFilters):
    if not _has_session(request):
        return RedirectResponse(_report_location("/auth/login", filters), status_code=303)
    report = ledger.report(filters.get("day"), filters.get("month"), symbol=filters.get("symbol"),
                           side=filters.get("side"), tag=filters.get("tag"))
    return templates.TemplateResponse(request=request, name="home.html", context={
        "report": report, "filters": filters, "review_tags": ledger.REVIEW_TAGS,
    })


def _review_page(request, trade, filters, review, *, saved=False, error="", revision=None, conflict=False):
    closed = datetime.fromisoformat(trade["closed_at"]).astimezone(ledger.KST)
    path = f'/trades/{trade["ticket"]}/review'
    return templates.TemplateResponse(request=request, name="review.html", context={
        "trade": trade, "closed": closed, "review": review, "saved": saved, "error": error,
        "action": _report_location(path, filters),
        "back": _report_location("/", filters or {"day": closed.date()}) + "#trade-detail",
        "review_tags": ledger.REVIEW_TAGS, "max_note": ledger.MAX_REVIEW_NOTE, "max_tags": ledger.MAX_REVIEW_TAGS,
        "revision": revision if revision is not None else ledger.review_revision(trade),
        "current_revision": ledger.review_revision(trade), "conflict": conflict,
        "current_review": trade.get("review", {}),
        "login": _report_location("/auth/login", {**filters, "review_ticket": trade["ticket"]}),
    }, status_code=409 if conflict else 400 if error else 200)


@app.get("/trades/{ticket}/review", dependencies=[Depends(require_access)])
def review_trade(request: Request, ticket: Ticket, filters: JournalFilters, saved: bool = False):
    trade = ledger.get_trade(ticket)
    if trade is None:
        raise HTTPException(404, "청산 거래를 찾을 수 없습니다.")
    return _review_page(request, trade, filters, trade.get("review", {}), saved=saved)


@app.post("/trades/{ticket}/review", dependencies=[Depends(require_access)])
async def save_trade_review(request: Request, ticket: Ticket, filters: JournalFilters):
    _require_same_origin(request)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        raise HTTPException(415)
    content = await _read_upload(request, max_bytes=8192)
    try:
        form = parse_qs(content.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                        max_num_fields=2 + len(ledger.REVIEW_TAGS), errors="strict")
        if set(form) - {"note", "tag", "revision"} or len(form.get("note", [])) != 1:
            raise ValueError
    except (UnicodeError, ValueError):
        raise HTTPException(400, "복기 메모와 태그 입력 형식을 확인해주세요.") from None
    note, tags = form["note"][0], form.get("tag", [])
    revision = form.get("revision", [""])[0]
    if len(form.get("revision", [])) > 1 or (revision and not re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{64})", revision)):
        raise HTTPException(400, "복기 편집 상태를 확인해주세요.")
    try:
        await run_in_threadpool(ledger.save_review, ticket, note, tags, revision=revision)
    except KeyError:
        raise HTTPException(404, "청산 거래를 찾을 수 없습니다.") from None
    except ValueError as error:
        trade = await run_in_threadpool(ledger.get_trade, ticket)
        if trade is None:
            raise HTTPException(404, "청산 거래를 찾을 수 없습니다.") from None
        return _review_page(request, trade, filters, {"note": note, "tags": tags}, error=str(error),
                            revision=revision, conflict=isinstance(error, ledger.ReviewConflict))
    return RedirectResponse(_report_location(_review_path(ticket), {**filters, "saved": "true"}), status_code=303)


@app.get("/reports/monthly.csv", dependencies=[Depends(require_access)])
def export_month(month: date, include_review: bool = False):
    suffix = "-with-review" if include_review else ""
    return Response(ledger.monthly_csv(month, include_review=include_review), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="trade-results-{month:%Y-%m}{suffix}.csv"'})


def _history_page(request, *, message="", error="", status=200):
    return templates.TemplateResponse(request=request, name="history.html", context={
        "history": ledger.history_status(), "message": message, "error": error,
    }, status_code=status)


@app.get("/history", dependencies=[Depends(require_access)])
def trade_history(request: Request, changed: Literal["reset", "restore"] | None = None):
    return _history_page(request, message={
        "reset": "거래 기록을 초기화했습니다.",
        "restore": "전체 거래 기록을 복구했습니다.",
    }.get(changed, ""))


@app.post("/history/{operation}", dependencies=[Depends(require_access)])
async def change_trade_history(request: Request, operation: Literal["reset", "restore"]):
    _require_same_origin(request)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/x-www-form-urlencoded":
        raise HTTPException(415)
    content = await _read_upload(request, max_bytes=256)
    try:
        form = parse_qs(content.decode("ascii"), strict_parsing=True, max_num_fields=2, errors="strict")
        revision = form.get("revision", [""])[0]
        if (set(form) != {"confirm", "revision"} or form["confirm"] != [operation]
                or not re.fullmatch(r"initial|[0-9a-f]{32}", revision)):
            raise ValueError
    except (UnicodeError, ValueError):
        return await run_in_threadpool(_history_page, request, error="확인 항목을 선택한 뒤 다시 시도해주세요.", status=400)
    if not await run_in_threadpool(ledger.update_history, revision, reset=operation == "reset"):
        return await run_in_threadpool(_history_page, request, error="기록 상태가 변경됐습니다. 현재 상태를 확인해주세요.", status=409)
    path = "/history?changed=reset" if operation == "reset" else "/history?changed=restore"
    return RedirectResponse(path, status_code=303)


@app.post("/reports", dependencies=[Depends(require_access)])
async def import_report(request: Request, currency: str, offset: str):
    if request.headers.get("origin") != os.getenv("TRADE_RESULTS_ORIGIN"):
        raise HTTPException(403, "거래 결과지에서 가져오기를 실행해주세요.")
    content = await _read_upload(request)
    try:
        data = await run_in_threadpool(report_parser.report_to_csv, bytes(content), currency, os.environ["TRADE_RESULTS_ACCOUNT"])
        result = await run_in_threadpool(ledger.import_trades, data, offset)
    except (ValueError, csv.Error):
        raise HTTPException(400, "보고서 형식과 브로커 시간대를 확인해주세요.") from None
    return result


async def _read_upload(request: Request, max_bytes: int = ledger.MAX_BYTES) -> bytes:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > max_bytes:
            raise HTTPException(413, "요청 크기 제한을 초과했습니다.")
        content.extend(chunk)
    return bytes(content)


@app.post("/trades/import")
async def import_closed_trades(request: Request):
    token = os.getenv("MT4_IMPORT_TOKEN", "")
    account = os.getenv("TRADE_RESULTS_ACCOUNT", "")
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token)
        or not re.fullmatch(ACCOUNT, account)
        or "origin" in request.headers
        or not hmac.compare_digest(request.headers.get("authorization", "").encode(), b"Bearer " + token.encode())
    ):
        raise HTTPException(404)
    if not hmac.compare_digest(request.headers.get("x-mt4-account", "").encode(), account.encode()):
        raise HTTPException(403, "설정한 MT4 계좌와 일치하지 않습니다.")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/csv":
        raise HTTPException(415, "CSV 형식만 지원합니다.")
    offset = os.getenv("MT4_SERVER_OFFSET", "")
    try:
        ledger.server_offset(offset)
    except ValueError:
        raise HTTPException(503, "브로커 시간대를 설정해야 합니다.") from None
    if request.headers.get("x-mt4-server-offset") != offset:
        raise HTTPException(400, "설정한 브로커 시간대와 일치하지 않습니다.")
    content = await _read_upload(request)
    try:
        source_updated_at = ledger.parse_source_timestamp(request.headers.get("x-mt4-source-updated-at"))
        return await run_in_threadpool(ledger.import_trades, content, offset, from_day=AUTO_IMPORT_FROM,
                                       source_updated_at=source_updated_at)
    except (ValueError, csv.Error):
        raise HTTPException(400, "거래 CSV의 시간대, 열 형식과 거래 내용을 확인해주세요.") from None
