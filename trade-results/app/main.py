import csv
import hmac
import os
import re
from datetime import date
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from app import ledger, report_parser

app = FastAPI(title="자동매매 결과지", docs_url=None, redoc_url=None, openapi_url=None)
auth = HTTPBasic(auto_error=False)
AUTO_IMPORT_FROM = date(2026, 12, 1)
ACCOUNT = r"[1-9][0-9]{0,18}"
directory = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=directory / "templates")
app.mount("/static", StaticFiles(directory=directory / "static"), name="static")


def require_access(credentials: HTTPBasicCredentials | None = Depends(auth)):
    password = os.getenv("TRADE_RESULTS_PASSWORD", "")
    if not re.fullmatch(r"[!-~]{16,128}", password) or not os.getenv("TRADE_RESULTS_ORIGIN"):
        raise HTTPException(503, "거래 결과지 인증 설정이 필요합니다.")
    if not re.fullmatch(ACCOUNT, os.getenv("TRADE_RESULTS_ACCOUNT", "")):
        raise HTTPException(503, "거래 결과지 인증 설정이 필요합니다.")
    if (not credentials or credentials.username != "viewer"
            or not hmac.compare_digest(credentials.password.encode(), password.encode())):
        raise HTTPException(401, "거래 결과지 인증이 필요합니다.", {"WWW-Authenticate": 'Basic realm="Trade Results"'})


@app.middleware("http")
async def private_headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/health")
def health():
    return {"service": "trade-results", "status": "ok"}


@app.get("/", dependencies=[Depends(require_access)])
def home(request: Request, day: date | None = None):
    return templates.TemplateResponse(request=request, name="home.html", context={"report": ledger.report(day)})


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


async def _read_upload(request: Request) -> bytes:
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > ledger.MAX_BYTES:
            raise HTTPException(413, "가져오기 파일은 1 MiB 이하만 지원합니다.")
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
        return await run_in_threadpool(ledger.import_trades, content, offset, from_day=AUTO_IMPORT_FROM)
    except (ValueError, csv.Error):
        raise HTTPException(400, "거래 CSV의 시간대, 열 형식과 거래 내용을 확인해주세요.") from None
