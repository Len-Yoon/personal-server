from uuid import uuid4
from typing import Literal
import json
import hashlib
from contextvars import ContextVar
from app.services import ha_backend
from app.services.library_preferences import read_ids
import os
import re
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

from app.services.book_search import search_books_async as search_books
from app.services.export_service import export_json, export_markdown, export_records
from app.services.book_service import (
    DB_PATH,
    create_chapter,
    create_chapters,
    create_memo,
    create_or_get_book,
    delete_book,
    delete_chapter,
    delete_memo,
    get_book,
    list_chapters,
    list_home,
    list_memos,
    memo_recovery_state,
    memo_trash_summary,
    purge_deleted_memos,
    restore_memo,
    restore_memo_revision,
    search_books_and_memos,
    update_chapter,
    update_chapter_comment,
    update_chapter_statuses,
    update_progress,
    update_memo_tags,
    update_memo,
)
from app.services.toc_service import fetch_toc_candidates
from app.services.write_safety import WriteConflict
from app.services.host_urls import portal_home_url, request_host_from_headers


from app.services import book_service
from app.services.database_errors import database_error_response
from app.services.readiness import database_ready
from app.services.import_service import install_routes as install_import_routes


@asynccontextmanager
async def _lifespan(application: FastAPI):
    # Initialize/migrate before readiness probes can gate user traffic.
    # A schema/storage failure aborts startup rather than advertising readiness.
    book_service.init_db()
    yield


app = FastAPI(lifespan=_lifespan, title="Book Memo")
app.add_exception_handler(sqlite3.OperationalError, database_error_response)

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
_PUBLIC_ORIGIN = "https://books.len.pe.kr"
_SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https://img.youtube.com https://image.aladin.co.kr https://image.yes24.com "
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
    if request.url.hostname == "books.len.pe.kr":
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
WRITE_AUTH_COOKIE = "book_memo_write_session"
WRITE_AUTH_MAX_AGE = int(os.getenv("MEMO_WRITE_SESSION_MAX_AGE", str(8 * 60 * 60)))
AUTH_SESSION_MAX_ENTRIES = max(1, int(os.getenv("AUTH_SESSION_MAX_ENTRIES", "1024")))
_WRITE_SESSIONS: dict[str, datetime] = {}
_WRITE_SESSIONS_LOCK = RLock()
_HA_AUTH_STATE = ContextVar('ha_auth_state', default=None)


def _portal_home_url(request: Request) -> str:
    return portal_home_url(request_host_from_headers(request.headers))


templates.env.globals["portal_home_url_for_request"] = _portal_home_url


@app.get("/")
async def home(
    request: Request,
    q: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    tag: str = Query(default=""),
    sort: Literal["default", "recent", "oldest", "title"] = "default",
    status: Literal["", "읽을 예정", "읽는 중", "완료", "보류"] = "",
    favorites: bool = False,
):
    favorite_ids = read_ids(request.cookies, "book_library_favorites")
    pinned_ids = read_ids(request.cookies, "book_library_pins")
    results = []
    error = ""

    if q.strip():
        try:
            results = await search_books(q)
        except Exception as exc:
            error = str(exc)

    books, total_books, current_page, available_tags, chapters_by_book = list_home(
        page, tag=tag, sort=sort, status=status,
        favorite_ids=favorite_ids if favorites else None, pinned_ids=pinned_ids,
    )
    active_tag = next((item for item in available_tags if item.casefold() == tag.strip().casefold()), tag.strip())
    total_pages = max(1, (total_books + 23) // 24)

    return templates.TemplateResponse(
        request=request, name="home.html",
        headers={"Cache-Control": "private, no-store"},
        context={
            "request": request,
            "title": "책 메모장",
            "query": q,
            "active_tag": active_tag,
            "sort": sort,
            "status_filter": status,
            "favorites_only": favorites,
            "favorite_ids": favorite_ids,
            "pinned_ids": pinned_ids,
            "available_tags": available_tags,
            "results": results,
            "books": books,
            "total_books": total_books,
            "current_page": current_page,
            "total_pages": total_pages,
            "chapters_by_book": chapters_by_book,
            "chapter_versions_by_book": {
                book["id"]: json.dumps({chapter["id"]: chapter["version"] for chapter in chapters_by_book[book["id"]]})
                for book in books
            },
            "error": error,
            "has_yes24_key": bool(os.getenv("YES24_API_KEY", "").strip()),
            "statuses": ["읽을 예정", "읽는 중", "완료", "보류"],
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
            "write_authenticated": _has_write_session(request),
        },
    )


@app.post("/books")
def create_book(
    request: Request,
    isbn: str = Form(...),
    external_id: str = Form(default=""),
    title: str = Form(...),
    authors: str = Form(default=""),
    publisher: str = Form(default=""),
    published_date: str = Form(default=""),
    description: str = Form(default=""),
    thumbnail: str = Form(default=""),
    preview_url: str = Form(default=""),
    source: str = Form(default="google_books"),
    titles: list[str] = Form(default=[]),
):
    _require_write_session(request)
    book = create_or_get_book(
        {
            "isbn": isbn,
            "external_id": external_id,
            "title": title,
            "authors": authors,
            "publisher": publisher,
            "published_date": published_date,
            "description": description,
            "thumbnail": thumbnail,
            "preview_url": preview_url,
            "source": source,
        }
    )

    if titles:
        create_chapters(book_id=book["id"], titles=titles)

    return RedirectResponse(url=f"/books/{book['id']}", status_code=303)


@app.post("/toc-candidates")
def get_unsaved_book_toc_candidates(
    isbn: str = Form(default=""),
    title: str = Form(default=""),
    external_id: str = Form(default=""),
    source: str = Form(default=""),
):
    try:
        return fetch_toc_candidates({"isbn": isbn, "title": title, "external_id": external_id, "source": source})
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from None


@app.get("/books/{book_id}")
def book_detail(request: Request, book_id: int, trash_page: int = 1):
    book = get_book(book_id)

    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    write_authenticated = _has_write_session(request)
    trash_summary = memo_trash_summary(book_id, trash_page) if write_authenticated else None
    if write_authenticated:
        memo_history, deleted_memos = (memo_recovery_state(book_id) if trash_summary["page"] == 1
                                       else memo_recovery_state(book_id, trash_page=trash_summary["page"]))
    else:
        memo_history, deleted_memos = {}, []
    return templates.TemplateResponse(
        request=request, name="book_detail.html",
        context={
            "request": request,
            "title": book["title"],
            "book": book,
            "chapters": list_chapters(book_id),
            "memos": list_memos(book_id),
            "memo_history": memo_history,
            "deleted_memos": deleted_memos,
            "trash_summary": trash_summary,
            "statuses": ["읽을 예정", "읽는 중", "완료", "보류"],
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
            "write_authenticated": write_authenticated,
        },
    )


@app.post("/books/{book_id}/delete")
def delete_saved_book(
    request: Request,
    book_id: int,
    redirect_to: str = Form(default=""),
):
    _require_write_session(request)

    if not delete_book(book_id):
        raise HTTPException(status_code=404, detail="Book not found")

    return RedirectResponse(url=_safe_redirect(redirect_to) or "/", status_code=303)


@app.post("/books/{book_id}/progress")
def update_book_progress(
    request: Request,
    book_id: int,
    reading_status: str = Form(...),
    current_page: int = Form(default=0),
    current_chapter: str = Form(default=""),
    progress_percent: int = Form(default=0),
    redirect_to: str = Form(default=""),
    expected_version: int = Form(default=0),
    request_id: str = Form(default=""),
):
    _require_write_session(request)
    if not get_book(book_id):
        raise HTTPException(status_code=404, detail="Book not found")

    try:
        saved = update_progress(
            book_id=book_id, reading_status=reading_status, current_page=current_page,
            current_chapter=current_chapter, progress_percent=progress_percent,
            expected_version=expected_version, request_id=request_id,
        )
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error
    if not saved:
        raise HTTPException(status_code=404, detail="Book not found")

    return RedirectResponse(url=_safe_redirect(redirect_to) or _book_path(book_id), status_code=303)


@app.post("/books/{book_id}/chapters")
def create_book_chapter(
    request: Request,
    book_id: int,
    title: str = Form(...),
    request_id: str = Form(default=""),
):
    _require_write_session(request)
    if not get_book(book_id):
        raise HTTPException(status_code=404, detail="Book not found")

    try:
        create_chapter(book_id=book_id, title=title, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    return RedirectResponse(url=_book_path(book_id), status_code=303)


@app.post("/books/{book_id}/chapters/bulk")
def create_book_chapters_bulk(
    request: Request,
    book_id: int,
    titles: list[str] = Form(default=[]),
):
    _require_write_session(request)
    if not get_book(book_id):
        raise HTTPException(status_code=404, detail="Book not found")

    try:
        create_chapters(book_id=book_id, titles=titles)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    return RedirectResponse(url=_book_path(book_id), status_code=303)


@app.post("/books/{book_id}/chapter-statuses")
def update_book_chapter_statuses(
    request: Request,
    book_id: int,
    done_chapter_ids: list[int] = Form(default=[]),
    redirect_to: str = Form(default=""),
    expected_versions: str = Form(default=""),
    request_id: str = Form(default=""),
):
    _require_write_session(request)
    if not get_book(book_id):
        raise HTTPException(status_code=404, detail="Book not found")

    try:
        versions = json.loads(expected_versions)
        if not isinstance(versions, dict) or any(
            not isinstance(key, str) or not key.isascii() or not key.isdecimal()
            or not isinstance(value, int) or isinstance(value, bool) or value < 1
            for key, value in versions.items()
        ):
            raise ValueError("invalid versions")
        parsed_versions = {int(key): value for key, value in versions.items()}
    except (ValueError, TypeError):
        raise HTTPException(status_code=409, detail="최신 목차 확인이 필요합니다. 입력을 복사하고 새로고침해주세요.")
    try:
        update_chapter_statuses(book_id=book_id, done_chapter_ids=done_chapter_ids, expected_versions=parsed_versions, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    return RedirectResponse(url=_safe_redirect(redirect_to) or _book_path(book_id), status_code=303)


@app.get("/books/{book_id}/toc-candidates")
def get_book_toc_candidates(book_id: int):
    book = get_book(book_id)

    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    try:
        return fetch_toc_candidates(book)
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from None


@app.post("/chapters/{chapter_id}")
def update_book_chapter(
    request: Request,
    chapter_id: int,
    is_done: str = Form(default="0"),
    comment: str = Form(default=""),
    redirect_to: str = Form(default=""),
    expected_version: int = Form(default=0),
    request_id: str = Form(default=""),
):
    _require_write_session(request)
    try:
        book_id = update_chapter(chapter_id=chapter_id, is_done=is_done == "1", comment=comment,
                                 expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    if not book_id:
        raise HTTPException(status_code=404, detail="Chapter not found")

    return RedirectResponse(url=_safe_redirect(redirect_to) or _book_path(book_id), status_code=303)


@app.post("/chapters/{chapter_id}/comment")
def update_book_chapter_comment(
    request: Request,
    chapter_id: int,
    comment: str = Form(default=""),
    redirect_to: str = Form(default=""),
    expected_version: int = Form(default=0),
    request_id: str = Form(default=""),
):
    _require_write_session(request)
    try:
        book_id = update_chapter_comment(chapter_id=chapter_id, comment=comment,
                                       expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    if not book_id:
        raise HTTPException(status_code=404, detail="Chapter not found")

    return RedirectResponse(url=_safe_redirect(redirect_to) or _book_path(book_id), status_code=303)


@app.post("/chapters/{chapter_id}/delete")
def delete_book_chapter(
    request: Request,
    chapter_id: int,
):
    _require_write_session(request)

    book_id = delete_chapter(chapter_id)

    if not book_id:
        raise HTTPException(status_code=404, detail="Chapter not found")

    return RedirectResponse(url=_book_path(book_id), status_code=303)


@app.post("/books/{book_id}/memos")
def create_book_memo(
    request: Request,
    book_id: int,
    chapter_id: int = Form(default=0),
    memo_title: str = Form(default=""),
    content: str = Form(...),
    page: int = Form(default=0),
    tags: str = Form(default=""),
    request_id: str = Form(default=""),
):
    _require_write_session(request)
    if not get_book(book_id):
        raise HTTPException(status_code=404, detail="Book not found")

    try:
        create_memo(
            book_id=book_id,
            chapter_id=chapter_id or None,
            title=memo_title,
            content=content,
            page=page,
            tags=tags,
            request_id=request_id,
        )
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    return RedirectResponse(url=_book_path(book_id), status_code=303)


@app.post("/memos/{memo_id}")
def edit_book_memo(
    request: Request, memo_id: int, memo_title: str = Form(default=""),
    content: str = Form(...), page: int = Form(default=0), chapter_id: int = Form(default=0),
    expected_version: int = Form(default=0), request_id: str = Form(default=""),
):
    _require_write_session(request)
    try:
        book_id = update_memo(memo_id, memo_title, content, page, chapter_id or None,
                              expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error
    if book_id is None:
        raise HTTPException(status_code=404, detail="Memo not found")
    return RedirectResponse(url=_book_path(book_id), status_code=303)


@app.post("/memos/{memo_id}/tags")
def edit_book_memo_tags(request: Request, memo_id: int, tags: str = Form(default=""), request_id: str = Form(default=""), expected_version: int = Form(default=0)):
    _require_write_session(request)
    try:
        book_id = update_memo_tags(memo_id, tags, request_id=request_id, expected_version=expected_version)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error
    if book_id is None:
        raise HTTPException(status_code=404, detail="Memo not found")
    return RedirectResponse(url=_book_path(book_id), status_code=303)


@app.post("/memos/{memo_id}/delete")
def delete_book_memo(
    request: Request,
    memo_id: int,
    expected_version: int | None = Form(default=None),
    request_id: str = Form(default=""),
):
    _require_write_session(request)

    try:
        book_id = delete_memo(memo_id, expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error

    if not book_id:
        raise HTTPException(status_code=404, detail="Memo not found")

    return RedirectResponse(url=_book_path(book_id), status_code=303)


@app.get("/ready")
def readiness():
    ready = database_ready(book_service.DB_PATH, book_service._schema_ready)
    return JSONResponse(status_code=200 if ready else 503,
                        content={"service": 'book-memo', "status": "ready" if ready else "unavailable"},
                        headers={"Cache-Control": "no-store"})


@app.get("/health")
def health():
    return {
        "service": "book-memo",
        "status": "ok",
    }


@app.get("/api/continue")
def continue_items(request: Request):
    token = os.getenv("PORTAL_CONTINUE_TOKEN", "").encode()
    authorization = request.headers.get("authorization", "").encode()
    if len(token) < 32 or not secrets.compare_digest(authorization, b"Bearer " + token):
        raise HTTPException(404, "Not Found", headers={"Cache-Control": "no-store"})
    return JSONResponse({"items": book_service.reading_resume()}, headers={"Cache-Control": "no-store"})


@app.get("/api/search")
def search_api(q: str = "", limit: int = 5):
    limit = max(1, min(limit, 20))
    return {
        "results": search_books_and_memos(q, limit=limit),
    }


@app.get("/api/export")
def export_library(request: Request, format: str = "json"):
    _require_write_session(request)
    if format not in {"json", "markdown"}:
        raise HTTPException(status_code=400, detail="지원하지 않는 내보내기 형식입니다.")

    raw_ids = request.query_params.getlist("id")
    selected_ids = None
    if raw_ids:
        if len(raw_ids) > 100 or any(not re.fullmatch(r"[1-9][0-9]*", value) or len(value) > 19 for value in raw_ids):
            raise HTTPException(status_code=400, detail="선택한 책 ID가 올바르지 않습니다.")
        ids = [int(value) for value in raw_ids]
        if any(value > 2**63 - 1 for value in ids) or len(set(ids)) != len(ids):
            raise HTTPException(status_code=400, detail="선택한 책 ID가 올바르지 않습니다.")
        selected_ids = set(ids)
    try:
        data = export_records(selected_ids)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if format == "json":
        content, media_type, extension = export_json(data), "application/json", "json"
    else:
        content, media_type, extension = export_markdown(data), "text/markdown", "md"
    return Response(
        content=content,
        media_type=f"{media_type}; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="book-memo-{"selected-" if selected_ids is not None else ""}export.{extension}"'
            ),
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


def _require_delete_password(request: Request, password: str) -> None:
    configured_password = os.getenv("DELETE_PASSWORD", "").strip()
    client = _client_id(request)

    if _auth_rate_limited(client):
        raise HTTPException(status_code=429, detail="비밀번호 실패가 반복되어 잠시 후 다시 시도해주세요.")

    if not configured_password:
        raise HTTPException(status_code=403, detail="삭제 비밀번호가 설정되지 않았습니다.")

    if not secrets.compare_digest(password.encode("utf-8"), configured_password.encode("utf-8")):
        if _record_auth_failure(client):
            raise HTTPException(status_code=429, detail="비밀번호 실패가 반복되어 잠시 후 다시 시도해주세요.")
        raise HTTPException(status_code=403, detail="삭제 비밀번호가 올바르지 않습니다.")
    _clear_auth_failures(client)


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
            "title": "책 메모 쓰기 로그인",
            "error": error,
            "next_path": next_path,
        },
        status_code=status_code,
    )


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


def _book_path(book_id: int) -> str:
    return str(app.url_path_for("book_detail", book_id=book_id))


def _safe_redirect(target: str) -> str:
    if not target.startswith("/") or target.startswith("//") or re.search(r"[\x00-\x1f\x7f]", target):
        return ""
    parts = urlsplit(target)
    if parts.path == "/":
        path = "/"
    elif parts.path == "/import":
        path = "/import"
    elif match := re.fullmatch(r"/books/([1-9][0-9]{0,18})", parts.path):
        path = _book_path(int(match[1]))
    else:
        return ""
    return str(URL(path).replace(query=parts.query, fragment=parts.fragment))


install_import_routes(app, _require_write_session, WRITE_AUTH_COOKIE, templates)


@app.post("/books/{book_id}/trash/purge")
def purge_memo_trash(request: Request, book_id: int, selection: str = Form(default=""), request_id: str = Form(default="")):
    _require_write_session(request)
    try:
        selected = json.loads(selection)
        purge_deleted_memos(book_id, selected, request_id)
    except ValueError as error:
        message = str(error) if not isinstance(error, json.JSONDecodeError) else "선택한 메모 정보가 올바르지 않습니다."
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=message) from error
    return RedirectResponse(url=_book_path(book_id) + "#memo-trash", status_code=303)


@app.post("/memos/{memo_id}/restore")
def restore_deleted_memo(request: Request, memo_id: int, expected_version: int = Form(default=0), request_id: str = Form(default="")):
    _require_write_session(request)
    try:
        parent_id = restore_memo(memo_id, expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error
    if parent_id is None:
        raise HTTPException(status_code=404, detail="Deleted memo not found")
    return RedirectResponse(url=f"/books/{parent_id}", status_code=303)


@app.post("/memos/{memo_id}/revisions/{revision_id}/restore")
def restore_previous_memo_body(request: Request, memo_id: int, revision_id: int, expected_version: int = Form(default=0), request_id: str = Form(default="")):
    _require_write_session(request)
    try:
        parent_id = restore_memo_revision(memo_id, revision_id, expected_version=expected_version, request_id=request_id)
    except ValueError as error:
        raise HTTPException(status_code=409 if isinstance(error, WriteConflict) else 400, detail=str(error)) from error
    if parent_id is None:
        raise HTTPException(status_code=404, detail="Memo revision not found")
    return RedirectResponse(url=f"/books/{parent_id}", status_code=303)
