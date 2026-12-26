from uuid import uuid4
from typing import Literal
import json
import hashlib
import re
from contextvars import ContextVar
from app.services import ha_backend
from app.services.library_preferences import read_ids
import os
import secrets
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from urllib.parse import quote, urlsplit

import fcntl

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.datastructures import URL
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from app.services.write_safety import WriteConflict

from app.services.memo_service import (
    DB_PATH,
    create_memo,
    create_or_get_video,
    delete_memo,
    delete_video,
    embed_url,
    get_video,
    list_memos,
    memo_recovery_state,
    memo_trash_summary,
    purge_deleted_memos,
    restore_memo,
    restore_memo_revision,
    list_export_records,
    list_home,
    search_videos_and_memos,
    update_memo,
    update_memo_tags,
)
from app.services.host_urls import portal_home_url, request_host_from_headers
from app.services.export_service import export_json, export_markdown

from app.services import memo_service
from app.services.database_errors import database_error_response
from app.services.readiness import database_ready
from app.services.import_service import install_routes as install_import_routes


@asynccontextmanager
async def _lifespan(application: FastAPI):
    # Initialize/migrate before readiness probes can gate user traffic.
    # A schema/storage failure aborts startup rather than advertising readiness.
    memo_service.init_db()
    yield


app = FastAPI(lifespan=_lifespan, title="Youtube Memo")
app.add_exception_handler(sqlite3.OperationalError, database_error_response)

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
_PUBLIC_ORIGIN = "https://memo.len.pe.kr"
_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https://img.youtube.com https://image.aladin.co.kr "
        "https://books.google.com https://covers.openlibrary.org; "
        "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'; frame-src 'self' https://www.youtube.com"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def _request_origin(request: Request) -> str:
    if request.url.hostname == "memo.len.pe.kr":
        return _PUBLIC_ORIGIN
    return str(request.base_url).rstrip("/")


@app.middleware("http")
async def apply_browser_security(request: Request, call_next):
    if request.method not in _SAFE_METHODS:
        expected_origin = _request_origin(request)
        if request.headers.get("origin") != expected_origin:
            response = JSONResponse(
                status_code=403,
                content={"detail": "Cross-origin requests are not allowed."},
            )
        else:
            response = await call_next(request)
    else:
        response = await call_next(request)

    for name, value in _SECURITY_HEADERS.items():
        response.headers[name] = value
    return response

app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")
templates.env.globals["new_request_id"] = lambda: uuid4().hex
AUTH_RATE_LIMIT_MAX_FAILURES = int(os.getenv("AUTH_RATE_LIMIT_MAX_FAILURES", "5"))
AUTH_RATE_LIMIT_WINDOW_SECONDS = int(os.getenv("AUTH_RATE_LIMIT_WINDOW_SECONDS", "300"))
AUTH_RATE_LIMIT_STATE_PATH = Path(
    os.getenv("AUTH_RATE_LIMIT_STATE_PATH", "").strip()
    or DB_PATH.parent / "auth-rate-limit-state.json"
)
_AUTH_FAILURES: dict[str, list[datetime]] = {}
WRITE_AUTH_COOKIE = "youtube_memo_write_session"
WRITE_AUTH_MAX_AGE = int(os.getenv("MEMO_WRITE_SESSION_MAX_AGE", str(8 * 60 * 60)))
AUTH_SESSION_MAX_ENTRIES = max(1, int(os.getenv("AUTH_SESSION_MAX_ENTRIES", "1024")))
_WRITE_SESSIONS: dict[str, datetime] = {}
_WRITE_SESSIONS_LOCK = RLock()
_HA_AUTH_STATE = ContextVar('ha_auth_state', default=None)


def _portal_home_url(request: Request) -> str:
    return portal_home_url(request_host_from_headers(request.headers))


templates.env.globals["portal_home_url_for_request"] = _portal_home_url


@app.get("/")
def home(
    request: Request,
    page: int = Query(default=1, ge=1),
    tag: str = "",
    sort: Literal["recent", "oldest", "title"] = "recent",
    favorites: bool = False,
):
    favorite_ids = read_ids(request.cookies, "youtube_library_favorites")
    pinned_ids = read_ids(request.cookies, "youtube_library_pins")
    selected_tag = tag.strip()
    videos, total_videos, current_page, available_tags = list_home(
        page, tag=selected_tag, sort=sort, favorite_ids=favorite_ids if favorites else None,
        pinned_ids=pinned_ids,
    )
    return templates.TemplateResponse(
        request=request, name="home.html",
        headers={"Cache-Control": "private, no-store"},
        context={
            "request": request,
            "title": "유튜브 메모장",
            "videos": videos,
            "total_videos": total_videos,
            "current_page": current_page,
            "total_pages": max(1, (total_videos + 23) // 24),
            "available_tags": available_tags,
            "selected_tag": selected_tag,
            "sort": sort,
            "favorites_only": favorites,
            "favorite_ids": favorite_ids,
            "pinned_ids": pinned_ids,
            "selected_tag_key": selected_tag.casefold(),
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
            "write_authenticated": _has_write_session(request),
        },
    )


@app.post("/videos")
def create_video(request: Request, url: str = Form(...)):
    _require_write_session(request)
    try:
        video = create_or_get_video(url)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    return RedirectResponse(
        url=f"/videos/{video['id']}",
        status_code=303,
    )


@app.get("/videos/{video_id}")
def video_detail(request: Request, video_id: int, trash_page: int = 1):
    video = get_video(video_id)

    if not video:
        raise HTTPException(status_code=404, detail="Video not found")

    write_authenticated = _has_write_session(request)
    trash_summary = memo_trash_summary(video_id, trash_page) if write_authenticated else None
    if write_authenticated:
        memo_history, deleted_memos = (memo_recovery_state(video_id) if trash_summary["page"] == 1
                                       else memo_recovery_state(video_id, trash_page=trash_summary["page"]))
    else:
        memo_history, deleted_memos = {}, []
    return templates.TemplateResponse(
        request=request, name="video_detail.html",
        context={
            "request": request,
            "title": video["title"],
            "video": video,
            "embed_url": embed_url(video["youtube_id"]),
            "video_watch_url": f"https://www.youtube.com/watch?v={quote(video['youtube_id'], safe='')}",
            "memos": list_memos(video_id),
            "memo_history": memo_history,
            "deleted_memos": deleted_memos,
            "trash_summary": trash_summary,
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
            "write_authenticated": write_authenticated,
        },
    )


@app.post("/videos/{video_id}/memos")
def create_video_memo(
    request: Request,
    video_id: int,
    memo_title: str = Form(default=""),
    content: str = Form(...),
    tags: str = Form(default=""),
    request_id: str = Form(default=""),
):
    _require_write_session(request)
    if not get_video(video_id):
        raise HTTPException(status_code=404, detail="Video not found")

    try:
        create_memo(video_id=video_id, title=memo_title, content=content, tags=tags, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    return RedirectResponse(
        url=_video_path(video_id),
        status_code=303,
    )


@app.post("/memos/{memo_id}/tags")
def update_video_memo_tags(request: Request, memo_id: int, tags: str = Form(default=""), request_id: str = Form(default=""), expected_version: int = Form(default=0)):
    _require_write_session(request)
    try:
        video_id = update_memo_tags(memo_id, tags, request_id=request_id, expected_version=expected_version)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error
    if video_id is None:
        raise HTTPException(status_code=404, detail="Memo not found")
    return RedirectResponse(url=_video_path(video_id), status_code=303)


@app.post("/videos/{video_id}/delete")
def delete_saved_video(
    request: Request,
    video_id: int,
    redirect_to: str = Form(default=""),
):
    _require_write_session(request)

    deleted = delete_video(video_id)

    if not deleted:
        raise HTTPException(status_code=404, detail="Video not found")

    return RedirectResponse(
        url=_safe_redirect(redirect_to) or "/",
        status_code=303,
    )


@app.post("/memos/{memo_id}/delete")
def delete_video_memo(
    request: Request,
    memo_id: int,
    expected_version: int | None = Form(default=None),
    request_id: str = Form(default=""),
):
    _require_write_session(request)

    try:
        video_id = delete_memo(memo_id, expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    if not video_id:
        raise HTTPException(status_code=404, detail="Memo not found")

    return RedirectResponse(
        url=_video_path(video_id),
        status_code=303,
    )


@app.post("/memos/{memo_id}")
def update_video_memo(
    request: Request,
    memo_id: int,
    memo_title: str = Form(default=""),
    content: str = Form(...),
    expected_version: int = Form(default=0),
    request_id: str = Form(default=""),
):
    _require_write_session(request)

    try:
        video_id = update_memo(memo_id=memo_id, title=memo_title, content=content,
                               expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    if not video_id:
        raise HTTPException(status_code=404, detail="Memo not found")

    return RedirectResponse(
        url=_video_path(video_id),
        status_code=303,
    )


@app.get("/ready")
def readiness():
    ready = database_ready(memo_service.DB_PATH, memo_service._schema_ready)
    return JSONResponse(status_code=200 if ready else 503,
                        content={"service": 'youtube-memo', "status": "ready" if ready else "unavailable"},
                        headers={"Cache-Control": "no-store"})


@app.get("/health")
def health():
    return {
        "service": "youtube-memo",
        "status": "ok",
    }


@app.get("/api/continue")
def continue_items(request: Request):
    token = os.getenv("PORTAL_CONTINUE_TOKEN", "").encode()
    authorization = request.headers.get("authorization", "").encode()
    if len(token) < 32 or not secrets.compare_digest(authorization, b"Bearer " + token):
        raise HTTPException(404, "Not Found", headers={"Cache-Control": "no-store"})
    return JSONResponse({"items": memo_service.recent_memos()}, headers={"Cache-Control": "no-store"})


@app.get("/api/search")
def search_api(q: str = "", limit: int = 5):
    limit = max(1, min(limit, 20))
    return {
        "results": search_videos_and_memos(q, limit=limit),
    }


@app.get("/api/export")
def export_records(request: Request, format: str = "json"):
    _require_write_session(request)
    if format not in {"json", "markdown"}:
        raise HTTPException(status_code=400, detail="지원하지 않는 내보내기 형식입니다.")

    raw_ids = request.query_params.getlist("id")
    video_ids = None
    if raw_ids:
        if len(raw_ids) > 100 or any(
            not value.isascii() or not value.isdecimal() or len(value) > 19
            or int(value) < 1 or int(value) > 2**63 - 1 for value in raw_ids
        ):
            raise HTTPException(status_code=400, detail="선택한 영상 ID가 올바르지 않습니다.")
        video_ids = [int(value) for value in raw_ids]
        if len(set(video_ids)) != len(video_ids):
            raise HTTPException(status_code=400, detail="중복된 영상 ID가 있습니다.")
    try:
        records = list_export_records(video_ids)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if format == "json":
        content = export_json(records)
        media_type = "application/json; charset=utf-8"
        filename = "youtube-memo-selected-export.json" if video_ids is not None else "youtube-memo-export.json"
    else:
        content = export_markdown(records)
        media_type = "text/markdown; charset=utf-8"
        filename = "youtube-memo-selected-export.md" if video_ids is not None else "youtube-memo-export.md"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/auth/login")
def write_login_page(request: Request, next_path: str = ""):
    return _write_login_response(request, next_path=_safe_redirect(next_path))


@app.post("/auth/login")
def write_login(request: Request, password: str = Form(default=""), next_path: str = Form(default="")):
    client = _client_id(request)
    safe_next_path = _safe_redirect(next_path)
    if _auth_rate_limited(client):
        return _write_login_response(request, "비밀번호 실패가 반복되어 잠시 후 다시 시도해주세요.", 429, safe_next_path)

    configured_password = os.getenv("DELETE_PASSWORD", "").strip()
    if not configured_password:
        return _write_login_response(request, "쓰기 비밀번호가 설정되지 않았습니다.", 403, safe_next_path)

    if not secrets.compare_digest(password.encode("utf-8"), configured_password.encode("utf-8")):
        if _record_auth_failure(client):
            return _write_login_response(request, "비밀번호 실패가 반복되어 잠시 후 다시 시도해주세요.", 429, safe_next_path)
        return _write_login_response(request, "비밀번호가 올바르지 않습니다.", 403, safe_next_path)

    _clear_auth_failures(client)
    response = RedirectResponse(url=safe_next_path or "/", status_code=303)
    response.set_cookie(
        WRITE_AUTH_COOKIE,
        _create_write_session(),
        httponly=True,
        secure=os.getenv("APP_ENV", "").strip().lower() == "production",
        samesite="lax",
        path="/",
        max_age=WRITE_AUTH_MAX_AGE,
    )
    return response


@app.post("/auth/logout")
def write_logout(request: Request, next_path: str = Form(default="")):
    _revoke_write_session(request.cookies.get(WRITE_AUTH_COOKIE, ""))
    response = RedirectResponse(url=_safe_redirect(next_path) or "/", status_code=303)
    response.delete_cookie(WRITE_AUTH_COOKIE, path="/")
    return response


def _require_write_session(request: Request) -> None:
    if not _has_write_session(request):
        if "text/html" in request.headers.get("accept", ""):
            login_path = f"/auth/login?next_path={quote(_browser_return_path(request), safe='')}"
            raise HTTPException(status_code=303, headers={"Location": login_path})
        raise HTTPException(status_code=401, detail="메모 쓰기 인증이 필요합니다.")


def _browser_return_path(request: Request) -> str:
    referer = urlsplit(request.headers.get("referer", ""))
    expected_origin = urlsplit(_request_origin(request))
    if (referer.scheme, referer.netloc) != (expected_origin.scheme, expected_origin.netloc):
        return "/"

    path = referer.path or "/"
    if referer.query:
        path = f"{path}?{referer.query}"
    return _safe_redirect(path) or "/"


@contextmanager
def _write_session_state():
    with _WRITE_SESSIONS_LOCK:
        if not ha_backend.enabled():
            yield
            return
        with ha_backend.runtime().state_transaction(ha_backend.SERVICE, "write-sessions", {}) as state:
            _WRITE_SESSIONS.clear()
            for token, value in state.items():
                if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{64}", token):
                    raise ha_backend.runtime().DatabaseUnavailable("invalid_shared_session_state")
                parsed = _parse_auth_failure_timestamp(value)
                if parsed is not None:
                    _WRITE_SESSIONS[token] = parsed
            yield
            state.clear()
            state.update({token: expiry.isoformat() for token, expiry in _WRITE_SESSIONS.items()})


def _write_session_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest() if ha_backend.enabled() else token


def _has_write_session(request: Request) -> bool:
    token = request.cookies.get(WRITE_AUTH_COOKIE, "")
    if not token:
        return False
    with _write_session_state():
        _prune_write_sessions()
        return _write_session_key(token) in _WRITE_SESSIONS


def _create_write_session() -> str:
    with _write_session_state():
        _prune_write_sessions()
        while len(_WRITE_SESSIONS) >= AUTH_SESSION_MAX_ENTRIES:
            oldest_token = min(_WRITE_SESSIONS, key=_WRITE_SESSIONS.get)
            _WRITE_SESSIONS.pop(oldest_token, None)
        token = secrets.token_urlsafe(32)
        while _write_session_key(token) in _WRITE_SESSIONS:
            token = secrets.token_urlsafe(32)
        _WRITE_SESSIONS[_write_session_key(token)] = datetime.now(timezone.utc) + timedelta(seconds=WRITE_AUTH_MAX_AGE)
        return token


def _revoke_write_session(token: str) -> None:
    if not token:
        return
    with _write_session_state():
        _WRITE_SESSIONS.pop(_write_session_key(token), None)


def _prune_write_sessions() -> None:
    now = datetime.now(timezone.utc)
    for token in [token for token, expires_at in _WRITE_SESSIONS.items() if expires_at <= now]:
        _WRITE_SESSIONS.pop(token, None)


def _write_login_response(request: Request, error: str = "", status_code: int = 200, next_path: str = ""):
    return templates.TemplateResponse(
        request=request, name="auth_login.html",
        context={
            "request": request,
            "title": "유튜브 메모 쓰기 로그인",
            "error": error,
            "next_path": next_path,
        },
        status_code=status_code,
    )


def _video_path(video_id: int) -> str:
    return str(app.url_path_for("video_detail", video_id=video_id))


def _safe_redirect(target: str) -> str:
    if not target.startswith("/") or target.startswith("//") or re.search(r"[\x00-\x1f\x7f]", target):
        return ""
    parts = urlsplit(target)
    if parts.path == "/":
        path = "/"
    elif parts.path == "/import":
        path = "/import"
    elif match := re.fullmatch(r"/videos/([1-9][0-9]{0,18})", parts.path):
        path = _video_path(int(match[1]))
    else:
        return ""
    return str(URL(path).replace(query=parts.query, fragment=parts.fragment))


def _auth_rate_limited(client: str) -> bool:
    with _auth_rate_limit_lock():
        _reload_auth_failures()
        if _prune_expired_auth_failures():
            _persist_auth_failures()
        return len(_AUTH_FAILURES.get(client, [])) >= AUTH_RATE_LIMIT_MAX_FAILURES


def _record_auth_failure(client: str) -> bool:
    """Record a failed attempt and report whether the client was already limited."""
    with _auth_rate_limit_lock():
        _reload_auth_failures()
        _prune_expired_auth_failures()
        failures = _AUTH_FAILURES.get(client, [])
        if len(failures) >= AUTH_RATE_LIMIT_MAX_FAILURES:
            return True
        failures.append(datetime.now(timezone.utc))
        _AUTH_FAILURES[client] = failures
        _persist_auth_failures()
        return False


def _clear_auth_failures(client: str) -> None:
    with _auth_rate_limit_lock():
        _reload_auth_failures()
        changed = _prune_expired_auth_failures()
        if _AUTH_FAILURES.pop(client, None) is not None:
            changed = True
        if changed:
            _persist_auth_failures()


@contextmanager
def _auth_rate_limit_lock():
    if ha_backend.enabled():
        with _WRITE_SESSIONS_LOCK, ha_backend.runtime().state_transaction(ha_backend.SERVICE, "auth-rate-limit", {}) as state:
            token = _HA_AUTH_STATE.set(state)
            try:
                yield
            finally:
                _HA_AUTH_STATE.reset(token)
        return
    lock_path = AUTH_RATE_LIMIT_STATE_PATH.with_name(f".{AUTH_RATE_LIMIT_STATE_PATH.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _reload_auth_failures() -> None:
    _AUTH_FAILURES.clear()
    if ha_backend.enabled():
        raw_state = _HA_AUTH_STATE.get()
    else:
        try:
            raw_state = json.loads(AUTH_RATE_LIMIT_STATE_PATH.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return

    if not isinstance(raw_state, dict):
        return
    for client, timestamps in raw_state.items():
        if not isinstance(client, str) or not isinstance(timestamps, list):
            continue
        failures = [_parse_auth_failure_timestamp(timestamp) for timestamp in timestamps]
        active_failures = [failure for failure in failures if failure is not None]
        if active_failures:
            _AUTH_FAILURES[client] = active_failures


def _parse_auth_failure_timestamp(timestamp: object) -> datetime | None:
    if not isinstance(timestamp, str):
        return None
    try:
        parsed = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _prune_expired_auth_failures() -> bool:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=AUTH_RATE_LIMIT_WINDOW_SECONDS)
    active = {
        client: [failed_at for failed_at in failures if failed_at >= cutoff]
        for client, failures in _AUTH_FAILURES.items()
    }
    active = {client: failures for client, failures in active.items() if failures}
    if active != _AUTH_FAILURES:
        _AUTH_FAILURES.clear()
        _AUTH_FAILURES.update(active)
        return True
    return False


def _persist_auth_failures() -> None:
    state = {
        client: [failed_at.isoformat() for failed_at in failures]
        for client, failures in _AUTH_FAILURES.items()
    }
    if ha_backend.enabled():
        shared = _HA_AUTH_STATE.get()
        if shared is None:
            raise ha_backend.runtime().DatabaseUnavailable("Shared auth state requires a transaction")
        shared.clear()
        shared.update(state)
        return
    temporary_path = AUTH_RATE_LIMIT_STATE_PATH.with_name(
        f".{AUTH_RATE_LIMIT_STATE_PATH.name}.{secrets.token_hex(8)}.tmp"
    )
    try:
        AUTH_RATE_LIMIT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with temporary_path.open("w", encoding="utf-8") as state_file:
            json.dump(state, state_file, ensure_ascii=False, separators=(",", ":"))
            state_file.flush()
            os.fsync(state_file.fileno())
        os.replace(temporary_path, AUTH_RATE_LIMIT_STATE_PATH)
    finally:
        temporary_path.unlink(missing_ok=True)


def _client_id(request: Request) -> str:
    forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded_for:
        return forwarded_for
    return request.client.host if request.client else "unknown"


install_import_routes(app, _require_write_session, WRITE_AUTH_COOKIE, templates)


@app.post("/videos/{video_id}/trash/purge")
def purge_memo_trash(request: Request, video_id: int, selection: str = Form(default=""), request_id: str = Form(default="")):
    _require_write_session(request)
    try:
        selected = json.loads(selection)
        purge_deleted_memos(video_id, selected, request_id)
    except ValueError as error:
        message = str(error) if not isinstance(error, json.JSONDecodeError) else "선택한 메모 정보가 올바르지 않습니다."
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=message) from error
    return RedirectResponse(url=_video_path(video_id) + "#memo-trash", status_code=303)


@app.post("/memos/{memo_id}/restore")
def restore_deleted_memo(request: Request, memo_id: int, expected_version: int = Form(default=0), request_id: str = Form(default="")):
    _require_write_session(request)
    try:
        parent_id = restore_memo(memo_id, expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error
    if parent_id is None:
        raise HTTPException(status_code=404, detail="Deleted memo not found")
    return RedirectResponse(url=f"/videos/{parent_id}", status_code=303)


@app.post("/memos/{memo_id}/revisions/{revision_id}/restore")
def restore_previous_memo_body(request: Request, memo_id: int, revision_id: int, expected_version: int = Form(default=0), request_id: str = Form(default="")):
    _require_write_session(request)
    try:
        parent_id = restore_memo_revision(memo_id, revision_id, expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error
    if parent_id is None:
        raise HTTPException(status_code=404, detail="Memo revision not found")
    return RedirectResponse(url=f"/videos/{parent_id}", status_code=303)
