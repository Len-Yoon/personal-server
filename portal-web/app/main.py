import hmac
import os
from contextlib import asynccontextmanager
from pathlib import Path
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from app.routers import admin, dashboard, files, portfolio
from app.services.http_metrics import HttpMetrics
from app.services.global_search import SEARCH_METRICS
from app.services.security import SECURITY_HEADERS
from app.services.ha_backend import runtime
from app.services.user_telemetry import USER_TELEMETRY, USER_EVENT_BODY_LIMIT

@asynccontextmanager
async def portal_lifespan(_app):
    from app.services import security
    from app.services.session_store import shared_wal_runtime_allowed
    store = security.AUTH_SESSION_STORE
    if store is not None:
        if not getattr(store, "is_postgres", False) and not shared_wal_runtime_allowed():
            raise RuntimeError("unsupported_sqlite_for_shared_wal")
        store.start()
    try:
        yield
    finally:
        if store is not None:
            store.close()


app = FastAPI(title="Personal Server Portal", lifespan=portal_lifespan)
if runtime() is not None:
    runtime().register_fastapi(app)
APP_DIR = Path(__file__).resolve().parent
PORTFOLIO_ALLOWED_PATHS = {"/", "/admin", "/admin/login", "/admin/save"}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
_PUBLIC_ORIGINS = {
    "len.pe.kr": "https://len.pe.kr",
    "portfolio.len.pe.kr": "https://portfolio.len.pe.kr",
    "file.len.pe.kr": "https://file.len.pe.kr",
    "admin.len.pe.kr": "https://admin.len.pe.kr",
}
_METRICS_PATH = "/internal/metrics"
_HTTP_METRICS = HttpMetrics()
_DEFAULT_BODY_LIMIT = 64 * 1024
_LARGE_FORM_LIMIT = 2 * 1024 * 1024
_LARGE_FORM_PATHS = {"/admin/save", "/files/download-bulk", "/files/delete-bulk", "/files/trash"}


def _request_origin(request: Request) -> str:
    return _PUBLIC_ORIGINS.get(request.url.hostname or "", str(request.base_url).rstrip("/"))


@app.middleware("http")
async def restrict_portfolio_host(request: Request, call_next):
    if (
        portfolio.is_portfolio_host(request)
        and request.url.path not in PORTFOLIO_ALLOWED_PATHS
        and not request.url.path.startswith("/static/")
    ):
        return PlainTextResponse("Not Found", status_code=404)
    return await call_next(request)


class RequestBodyLimitMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in _SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        path = scope["path"].rstrip("/")
        if path == "/files/upload":
            limit = files.file_store.MAX_UPLOAD_BYTES + files.file_store.CHUNK_SIZE
        elif path == "/files/uploads":
            limit = files.file_store.MAX_UPLOAD_TOTAL_BYTES + files.file_store.CHUNK_SIZE
        elif path == "/admin/events":
            limit = USER_EVENT_BODY_LIMIT
        elif path in _LARGE_FORM_PATHS:
            limit = _LARGE_FORM_LIMIT
        else:
            limit = _DEFAULT_BODY_LIMIT

        headers = dict(scope.get("headers", ()))
        content_length = headers.get(b"content-length", b"")
        if content_length.isdigit() and (len(content_length) > 20 or int(content_length) > limit):
            await self._reject(scope, receive, send)
            return

        received = 0
        too_large = False

        async def limited_receive():
            nonlocal received, too_large
            if too_large:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            if not too_large:
                await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not too_large:
                raise
        if too_large:
            await self._reject(scope, receive, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(status_code=413, content={"detail": "요청 본문이 너무 큽니다."})
        await response(scope, receive, send)


app.add_middleware(RequestBodyLimitMiddleware)


@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    return response


@app.middleware("http")
async def reject_cross_origin_unsafe_requests(request: Request, call_next):
    scheduler_without_origin = (
        request.method == "POST"
        and request.url.path == "/internal/homeops/scan"
        and "origin" not in request.headers
        and admin.homeops_scheduler_secret_valid(request.headers.get("x-homeops-scheduler-secret", ""))
    )
    if request.method in _SAFE_METHODS or request.headers.get("origin") == _request_origin(request) or scheduler_without_origin:
        return await call_next(request)

    response = JSONResponse(
        status_code=403,
        content={"detail": "Cross-origin requests are not allowed."},
    )
    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)
    return response


@app.middleware("http")
async def record_http_metrics(request: Request, call_next):
    started_at = perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        _record_http_metric(request, status_code=500, started_at=started_at)
        raise
    _record_http_metric(request, status_code=response.status_code, started_at=started_at)
    return response


def _record_http_metric(request: Request, *, status_code: int, started_at: float) -> None:
    if request.url.path != _METRICS_PATH:
        route = request.scope.get("route")
        route_template = getattr(route, "path", None) or "unmatched"
        if (
            route_template == "/"
            and request.method == "GET"
            and request.query_params.get("q", "").strip()
            and not portfolio.is_portfolio_host(request)
        ):
            route_template = "/search"
        _HTTP_METRICS.record(
            method=request.method,
            route=route_template,
            status_code=status_code,
            duration_seconds=perf_counter() - started_at,
        )

app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")

app.include_router(dashboard.router)
app.include_router(admin.router)
app.include_router(files.router)
app.include_router(portfolio.router)


@app.get(_METRICS_PATH, response_class=PlainTextResponse)
def internal_metrics(request: Request):
    configured_token = os.getenv("PORTAL_METRICS_BEARER_TOKEN", "")
    authorization = request.headers.get("authorization", "")
    if not configured_token or not hmac.compare_digest(authorization, f"Bearer {configured_token}"):
        return PlainTextResponse("Not Found\n", status_code=404)
    return Response(
        content=_HTTP_METRICS.render() + SEARCH_METRICS.render() + USER_TELEMETRY.render(),
        headers={"content-type": "text/plain; version=0.0.4"},
    )


@app.get("/health")
def health():
    return {
        "service": "portal-web",
        "status": "ok"
    }


@app.get("/ready")
def ready():
    from app.services import file_store, ha_files, security
    from app.services.session_store import shared_wal_runtime_allowed
    if (backend := runtime()) is not None:
        try:
            backend.require_schema("portal-web", "state", ["shared_state"])
            ha_files.check_storage_ready()
            ok = security.AUTH_SESSION_STORE is not None and security.AUTH_SESSION_STORE.ready()
        except Exception:
            ok = False
        return JSONResponse(status_code=200 if ok else 503, content={"service": "portal-web", "status": "ready" if ok else "not_ready", "node_id": backend.node_id()})
    checks = {
        "storage": file_store.STORAGE_PATH.is_dir() and os.access(file_store.STORAGE_PATH, os.R_OK | os.W_OK | os.X_OK),
        "auth_state": security.AUTH_RATE_LIMIT_STATE_PATH.parent.is_dir() and os.access(security.AUTH_RATE_LIMIT_STATE_PATH.parent, os.R_OK | os.W_OK | os.X_OK),
        "shared_sessions": security.AUTH_SESSION_STORE is None or (shared_wal_runtime_allowed() and security.AUTH_SESSION_STORE.ready()),
        "credentials": not security.is_production_environment() or all((os.getenv("FILE_MANAGER_ACCESS_PASSWORD", "").strip(), security.admin_password(), os.getenv("HOMEOPS_EXECUTOR_SHARED_SECRET", "").strip())),
    }
    ok = all(checks.values())
    return JSONResponse(status_code=200 if ok else 503, content={"service": "portal-web", "status": "ready" if ok else "not_ready", "checks": checks})
