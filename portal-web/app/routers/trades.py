import csv
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from app.routers import files
from app.services import trade_results
from app.services.host_urls import portal_home_url, request_host_from_headers

router = APIRouter()
templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")


@router.post("/trades/import")
async def import_closed_trades(request: Request):
    if not trade_results.enabled() or not trade_results.token_valid(request.headers.get("authorization", "")):
        raise HTTPException(404)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/csv":
        raise HTTPException(415, "CSV 형식만 지원합니다.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > trade_results.MAX_BYTES:
            raise HTTPException(413, "거래 CSV가 너무 큽니다.")
        body.extend(chunk)
    try:
        return await run_in_threadpool(
            trade_results.import_trades, bytes(body), request.headers.get("x-mt4-server-offset", ""),
        )
    except (ValueError, csv.Error):
        raise HTTPException(400, "거래 CSV의 시간대, 열 형식과 거래 내용을 확인해주세요.") from None


@router.get("/files/trades")
def trade_report(request: Request, day: date | None = None):
    if not files._has_file_access(request):
        return files._file_login_response(request, resume="trades")
    return templates.TemplateResponse(
        request=request, name="trade_results.html", headers={"Cache-Control": "no-store"},
        context={
            "title": "자동매매 결과지",
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
            "enabled": trade_results.enabled(),
            "report": trade_results.report(day),
        },
    )
