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
directory = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=directory / "templates")
app.mount("/static", StaticFiles(directory=directory / "static"), name="static")


def require_access(credentials: HTTPBasicCredentials | None = Depends(auth)):
    password = os.getenv("TRADE_RESULTS_PASSWORD", "")
    if not re.fullmatch(r"[!-~]{16,128}", password) or not os.getenv("TRADE_RESULTS_ORIGIN"):
        raise HTTPException(503, "거래 결과지 인증 설정이 필요합니다.")
    if not re.fullmatch(r"[0-9]{1,16}", os.getenv("TRADE_RESULTS_ACCOUNT", "")):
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
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > ledger.MAX_BYTES:
            raise HTTPException(413, "보고서는 1 MiB 이하만 지원합니다.")
        content.extend(chunk)
    try:
        data = await run_in_threadpool(report_parser.report_to_csv, bytes(content), currency, os.environ["TRADE_RESULTS_ACCOUNT"])
        result = await run_in_threadpool(ledger.import_trades, data, offset)
    except (ValueError, csv.Error):
        raise HTTPException(400, "보고서 형식과 브로커 시간대를 확인해주세요.") from None
    return result
