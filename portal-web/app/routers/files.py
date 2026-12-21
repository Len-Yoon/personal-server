import os
import secrets
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.background import BackgroundTask
from fastapi.templating import Jinja2Templates

from app.services import continue_view, file_preview, file_store, ha_files, upload_requests
from app.services.host_urls import portal_home_url, request_host_from_headers, service_base_urls
from app.services.security import (
    password_matches,
    append_security_event,
    auth_rate_limited,
    clear_auth_failures,
    create_auth_session,
    has_auth_session,
    requires_secure_cookie,
    record_auth_failure,
)


class FileAccessRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        if self.methods.isdisjoint({"POST", "PUT", "PATCH", "DELETE"}) or self.path == "/files/login":
            return handler

        async def authenticated_handler(request):
            # FastAPI parses form data before calling the endpoint.
            await run_in_threadpool(_require_file_access, request)
            return await handler(request)

        return authenticated_handler


router = APIRouter(prefix="/files", route_class=FileAccessRoute)
templates = Jinja2Templates(directory=Path(__file__).resolve().parents[1] / "templates")
templates.env.filters["filesize"] = file_store.format_size
FILE_ACCESS_COOKIE = "file_manager_access"
FILE_ACCESS_MAX_AGE = 8 * 60 * 60
_PRIVATE_HEADERS = {"Cache-Control": "private, no-store"}
_PREVIEW_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; img-src data:; style-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "Referrer-Policy": "no-referrer",
}


@router.post("/login")
def file_login(request: Request, password: str = Form(""), next_path: str = Form(""),
               article_url: Annotated[str, Form()] = "", article_title: Annotated[str, Form()] = "",
               resume: Annotated[str, Form()] = ""):
    article = _bookmark_prefill(article_url, article_title) if article_url or article_title else None
    destination = _directory_url(next_path)
    if article:
        destination = '/files/bookmarks/prepare?' + urlencode(article)
    elif resume == '1':
        destination = '/files/continue'
    if not _file_access_required():
        return RedirectResponse(url=destination, status_code=303)

    client = _client_id(request)
    if auth_rate_limited("file_access", client):
        append_security_event("file_access_rate_limited", client=client)
        return _file_login_response(
            request,
            "잠시 후 다시 시도해주세요.",
            status_code=429,
            next_path=next_path, article=article, resume=resume == "1",
        )

    configured_password = _file_access_password()
    if not configured_password:
        append_security_event("file_access_password_missing")
        return _file_login_response(
            request,
            "파일함 비밀번호가 설정되지 않았습니다.",
            status_code=403,
            next_path=next_path, article=article, resume=resume == "1",
        )

    if not password_matches(password, configured_password):
        if record_auth_failure("file_access", client):
            append_security_event("file_access_rate_limited", client=client)
            return _file_login_response(
                request,
                "잠시 후 다시 시도해주세요.",
                status_code=429,
                next_path=next_path, article=article, resume=resume == "1",
            )
        append_security_event("file_access_password_failed", client=client)
        return _file_login_response(
            request,
            "파일함 비밀번호가 올바르지 않습니다.",
            status_code=403,
            next_path=next_path, article=article, resume=resume == "1",
        )

    clear_auth_failures("file_access", client)
    append_security_event("file_access_granted", client=client)
    response = RedirectResponse(url=destination, status_code=303)
    response.set_cookie(
        FILE_ACCESS_COOKIE,
        create_auth_session("file_access", FILE_ACCESS_MAX_AGE),
        httponly=True,
        samesite="lax",
        secure=requires_secure_cookie(request),
        path="/files",
        max_age=FILE_ACCESS_MAX_AGE,
    )
    return response


@router.get("")
def files_home(request: Request, path: str = ""):
    if not _has_file_access(request):
        if _file_access_required() and not _file_access_password():
            return _file_login_response(
                request,
                "파일함 비밀번호가 설정되지 않았습니다.",
                status_code=403,
                next_path=path,
            )
        return _file_login_response(request, next_path=path)

    try:
        directory = file_store.get_directory(path)
    except (ValueError, FileNotFoundError, NotADirectoryError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return templates.TemplateResponse(
        request=request, name="files.html",
        headers=_PRIVATE_HEADERS,
        context={
            "request": request,
            "title": "파일함",
            "directory": directory,
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
        },
    )


@router.get("/continue")
async def continue_home(request: Request, pin: Annotated[str, Query(max_length=1024)] = ""):
    if not _has_file_access(request):
        return _file_login_response(request, resume=True)
    if pin:
        from app.services import file_management

        try:
            await run_in_threadpool(file_management.validate_folder, pin)
        except (ValueError, FileNotFoundError, NotADirectoryError):
            raise HTTPException(404, "폴더를 찾을 수 없습니다.") from None
    host = request_host_from_headers(request.headers)
    books, videos = await continue_view.load_resume_items()
    return templates.TemplateResponse(
        request=request, name="continue_view.html",
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        context={
            "title": "이어서 보기",
            "portal_home_url": portal_home_url(host),
            "service_urls": service_base_urls(host),
            "books": books,
            "videos": videos,
            "folder_path": pin,
        },
    )


@router.get("/search")
def search_files(request: Request, path: str = "", q: str = ""):
    _require_file_access(request)
    from app.services import file_management

    results = None
    error = ""
    status = 200
    try:
        results = file_management.search(q, scope=path)
    except (FileNotFoundError, NotADirectoryError):
        error, status = "검색할 폴더를 찾을 수 없습니다.", 404
    except ValueError as exc:
        error, status = str(exc), 400
    except OSError:
        error, status = "현재 파일을 검색할 수 없습니다. 잠시 후 다시 시도해주세요.", 503
    return templates.TemplateResponse(
        request=request, name="file_search.html", status_code=status,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        context={
            "title": "파일함 검색",
            "search_path": path,
            "q": q,
            "results": results,
            "error": error,
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
        },
    )


@router.get('/analysis')
def file_analysis_page(request: Request, path: Annotated[str, Query(max_length=4096)] = ''):
    _require_file_access(request)
    from app.services import file_analysis

    result, error, status = None, '', 200
    try:
        result = file_analysis.analyze(path)
    except (FileNotFoundError, NotADirectoryError):
        error, status = '분석할 폴더를 찾을 수 없습니다.', 404
    except file_analysis.AnalysisIncomplete as exc:
        error, status = str(exc), 503
    except ValueError:
        error, status = '허용되지 않는 분석 경로입니다.', 400
    except (OSError, sqlite3.OperationalError):
        error, status = '분석을 완료하지 못했습니다. 파일함 상태를 확인하고 다시 시도해주세요.', 503
    return templates.TemplateResponse(
        request=request, name='file_analysis.html', status_code=status,
        headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'},
        context={
            'title': '파일함 용량 분석', 'analysis_path': path, 'analysis': result, 'error': error,
            'portal_home_url': portal_home_url(request_host_from_headers(request.headers)),
        },
    )


@router.post("/upload")
def upload_file(path: str = Form(""), upload: UploadFile = File(...)):
    try:
        file_store.save_upload(path, upload)
    except FileExistsError as exc:
        append_security_event("file_upload_blocked", path=path, reason=str(exc))
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, FileNotFoundError, NotADirectoryError) as exc:
        append_security_event("file_upload_blocked", path=path, reason=str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return _redirect_to_directory(path)


@router.get("/uploads/{request_id}")
def upload_result(request: Request, request_id: str):
    _require_file_access(request)
    headers = {"Cache-Control": "no-store"}
    try:
        return JSONResponse(file_store.upload_request_status(request_id), headers=headers)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc), headers=headers) from exc
    except (OSError, upload_requests.UploadRequestUnavailable) as exc:
        raise HTTPException(status_code=503, detail="저장 결과를 확인할 수 없습니다.", headers=headers) from exc


@router.post("/uploads")
def upload_files(request: Request, path: str = Form(""), uploads: list[UploadFile] = File(...),
                 request_id: str = Form("")):
    try:
        if request_id:
            saved_count = file_store.save_upload_request(path, uploads, request_id)
        else:
            saved_count = file_store.save_uploads(path, uploads)
    except upload_requests.UploadRequestConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc), headers={"Cache-Control": "no-store"}) from exc
    except upload_requests.UploadRequestUnavailable as exc:
        raise HTTPException(status_code=503, detail="저장 결과를 확인 중입니다.", headers={"Cache-Control": "no-store"}) from exc
    except FileExistsError as exc:
        append_security_event("file_upload_blocked", path=path, reason=str(exc))
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ValueError, FileNotFoundError, NotADirectoryError) as exc:
        append_security_event("file_upload_blocked", path=path, reason=str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        if not request_id:
            raise
        raise HTTPException(status_code=503, detail="저장 결과를 확인할 수 없습니다.", headers={"Cache-Control": "no-store"}) from exc

    if request.headers.get("accept") == "application/json":
        return JSONResponse({"uploaded": True, "count": saved_count}, headers={"Cache-Control": "no-store"})
    return _redirect_to_directory(path)


@router.post("/folders")
def create_folder(path: str = Form(""), name: str = Form("")):
    try:
        file_store.create_directory(path, name)
    except FileExistsError as exc:
        raise HTTPException(status_code=400, detail="이미 같은 이름의 폴더가 있습니다.") from exc
    except (ValueError, FileNotFoundError, NotADirectoryError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return _redirect_to_directory(path)


@router.get("/download")
def download_file(request: Request, path: str):
    _require_file_access(request)
    try:
        file_path = file_store.get_download_path(path)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    append_security_event("file_downloaded", path=path)
    return FileResponse(file_path, filename=file_path.name, headers=_PRIVATE_HEADERS)


@router.get("/preview")
def preview_file(
    request: Request,
    path: Annotated[str, Query(min_length=1, max_length=16384)],
    page: Annotated[int, Query(ge=1, le=file_preview.MAX_PDF_PAGES)] = 1,
):
    _require_file_access(request)
    preview = None
    message, status = "", 200
    try:
        preview = file_preview.load(path, page)
    except ha_files.PreviewSizeExceeded:
        message, status = "미리보기 용량 한도를 초과했습니다.", 413
    except file_preview.PreviewUnavailable as exc:
        message, status = str(exc), exc.status
    except (ValueError, FileNotFoundError, NotADirectoryError):
        raise HTTPException(404, "파일을 찾을 수 없습니다.") from None
    except OSError:
        message, status = "현재 파일을 읽을 수 없습니다. 잠시 후 다시 시도해주세요.", 503

    return templates.TemplateResponse(
        request=request, name="file_preview.html", status_code=status,
        headers=_PREVIEW_HEADERS,
        context={
            "title": "파일 미리보기",
            "path": path,
            "name": Path(path).name,
            "folder_url": _directory_url(path.strip("/").rpartition("/")[0]),
            "preview": preview,
            "page": page,
            "message": message,
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
        },
    )


@router.post("/download-bulk")
def download_files(paths: list[str] = Form(...)):
    requested_paths = list(dict.fromkeys(path for path in paths if path.strip()))
    if not requested_paths:
        raise HTTPException(status_code=400, detail="다운로드할 파일이 없습니다.")

    try:
        file_store.validate_download_limits(requested_paths)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise HTTPException(status_code=404, detail="다운로드할 항목을 찾을 수 없습니다.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    archive_file = tempfile.NamedTemporaryFile(prefix="file-vault-", suffix=".zip", delete=False)
    archive_path = Path(archive_file.name)
    archive_file.close()

    try:
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            file_store.write_download_archive(archive, requested_paths)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as exc:
        archive_path.unlink(missing_ok=True)
        raise HTTPException(status_code=404, detail="다운로드할 항목을 찾을 수 없습니다.") from exc
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        archive_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="ZIP 파일을 생성할 수 없습니다.") from exc
    except ValueError as exc:
        archive_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    try:
        append_security_event("files_downloaded", count=len(requested_paths))
    except Exception:
        archive_path.unlink(missing_ok=True)
        raise
    return FileResponse(
        archive_path,
        filename="files.zip",
        media_type="application/zip",
        headers=_PRIVATE_HEADERS,
        background=BackgroundTask(_remove_temporary_file, archive_path),
    )


def _remove_temporary_file(path: Path) -> None:
    path.unlink(missing_ok=True)


@router.post("/delete")
def delete_item(request: Request, path: str = Form(""), delete_password: str = Form("")):
    _require_delete_password(request, delete_password)

    try:
        file_store.delete_item(path)
    except file_store.DeletionAuditError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    parent = "/".join(path.strip("/").split("/")[:-1])
    return _redirect_to_directory(parent)


@router.post("/delete-bulk")
def delete_items(
    request: Request,
    current_path: str = Form(""),
    paths: list[str] = Form(...),
    delete_password: str = Form(""),
):
    _require_delete_password(request, delete_password)

    try:
        validated = file_store.validate_delete_items(paths)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    deleted = []
    for index, path in enumerate(validated):
        try:
            file_store.delete_item(path)
            deleted.append(path)
        except file_store.DeletionAuditError:
            deleted.append(path)
            return JSONResponse(status_code=207, content={
                "ok": False, "deleted": deleted, "failed": validated[index + 1:],
                "audit_recorded": False,
                "detail": "삭제한 항목의 보안 기록 저장에 실패하여 나머지 삭제를 중지했습니다. 목록을 확인해주세요.",
                "redirect": _directory_url(current_path),
            })
        except (ValueError, OSError):
            # A directory may itself have been partially removed. Do not imply
            # rollback or repeat the request; refresh the authoritative listing.
            return JSONResponse(status_code=207, content={
                "ok": False, "deleted": deleted, "failed": validated[index:],
                "detail": "일부 항목의 삭제를 완료하지 못했습니다. 목록을 새로 확인해주세요.",
                "redirect": _directory_url(current_path),
            })
    return {"ok": True, "deleted": deleted, "failed": [], "redirect": _directory_url(current_path)}


def _redirect_to_directory(path: str) -> RedirectResponse:
    return RedirectResponse(url=_directory_url(path), status_code=303)


def _directory_url(path: str) -> str:
    url = "/files"
    if path:
        url = f"{url}?{urlencode({'path': path})}"
    return url


def _file_access_password() -> str:
    return os.getenv("FILE_MANAGER_ACCESS_PASSWORD", "").strip()


def _file_access_required() -> bool:
    configured = os.getenv("FILE_MANAGER_AUTH_REQUIRED", "").strip().lower()
    # Only an explicitly selected local environment may opt out. Missing or
    # misspelled production configuration must never expose the file store.
    local = os.getenv("APP_ENV", "").strip().lower() in {"development", "test"}
    return not (local and configured in {"0", "false", "no", "off"})


def _has_file_access(request: Request) -> bool:
    if not _file_access_required():
        return True
    cookie = request.cookies.get(FILE_ACCESS_COOKIE, "")
    return bool(cookie) and has_auth_session("file_access", cookie)


def _require_file_access(request: Request) -> None:
    if not _has_file_access(request):
        if _file_access_required() and not _file_access_password():
            raise HTTPException(status_code=403, detail="파일함 비밀번호가 설정되지 않았습니다.")
        raise HTTPException(status_code=401, detail="파일함 인증이 필요합니다.")


def _file_login_response(
    request: Request,
    error: str = "",
    status_code: int = 200,
    next_path: str = "",
    article: dict | None = None,
    resume: bool = False,
):
    return templates.TemplateResponse(
        request=request, name="file_login.html",
        context={
            "request": request,
            "title": "파일함 인증",
            "error": error,
            "next_path": next_path,
            "article": article,
            "resume": resume,
            "portal_home_url": portal_home_url(request_host_from_headers(request.headers)),
        },
        headers={'Cache-Control': 'no-store'} if article or resume else None,
        status_code=status_code,
    )


def _require_delete_password(request: Request, password: str) -> None:
    configured_password = (
        os.getenv("DELETE_PASSWORD", "").strip()
        or os.getenv("FILE_MANAGER_PASSWORD", "").strip()
    )
    client = _client_id(request)

    if auth_rate_limited("file_delete", client):
        append_security_event("delete_password_rate_limited", client=client)
        raise HTTPException(status_code=429, detail="삭제 비밀번호 실패가 반복되어 잠시 후 다시 시도해주세요.")

    if not configured_password:
        append_security_event("delete_password_missing_config")
        raise HTTPException(status_code=403, detail="삭제 비밀번호가 설정되지 않았습니다.")

    if not password_matches(password, configured_password):
        if record_auth_failure("file_delete", client):
            append_security_event("delete_password_rate_limited", client=client)
            raise HTTPException(status_code=429, detail="삭제 비밀번호 실패가 반복되어 잠시 후 다시 시도해주세요.")
        append_security_event("delete_password_failed")
        raise HTTPException(status_code=403, detail="삭제 비밀번호가 올바르지 않습니다.")
    clear_auth_failures("file_delete", client)


def _client_id(request: Request) -> str:
    forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded_for:
        return forwarded_for
    return request.client.host if request.client else "unknown"


def _file_tools_response(request: Request, q: str = '', page: int = 1, *,
                         status_code: int = 200, move_retry: dict | None = None,
                         restore_retry: dict | None = None):
    from app.services import file_management
    try:
        results = file_management.search(q) if q else {'items': [], 'truncated': False}
        trash_page = file_management.trash_page(page=page)
    except (ValueError, OSError):
        if move_retry is None and restore_retry is None:
            raise HTTPException(400, '파일 관리 정보를 확인할 수 없습니다.') from None
        results, trash_page = {'items': [], 'truncated': False}, None
    return templates.TemplateResponse(
        request=request, name='file_tools.html', status_code=status_code,
        headers={'Cache-Control': 'no-store'},
        context={
            'portal_home_url': portal_home_url(request_host_from_headers(request.headers)),
            'title': '파일 검색·휴지통',
            'q': q,
            'results': results,
            'trash_items': trash_page['items'] if trash_page is not None else [],
            'trash_page': trash_page,
            'move_retry': move_retry,
            'restore_retry': restore_retry,
        },
    )


@router.get('/tools')
def file_tools(request: Request, q: str = '', page: int = 1):
    _require_file_access(request)
    return _file_tools_response(request, q, page)


@router.post('/move')
def move_item(request: Request, path: str = Form(...), destination: str = Form(''),
              name: str = Form(''), tools_form: str = Form('')):
    from app.services import file_management
    try:
        moved = file_management.move(path, destination, name or None)
    except FileExistsError:
        status_code, detail = 409, '이미 같은 이름의 항목이 있습니다.'
    except (ValueError, OSError):
        status_code, detail = 400, '이동할 항목과 대상 폴더를 확인해주세요.'
    else:
        return _redirect_to_directory('/'.join(moved.split('/')[:-1]))

    if tools_form != '1':
        raise HTTPException(status_code, detail)
    if status_code == 409:
        detail += ' 다른 이름이나 대상 폴더를 선택해주세요.'
    return _file_tools_response(request, status_code=status_code, move_retry={
        'detail': detail, 'path': path[:4096], 'destination': destination[:4096], 'name': name[:255],
    })


@router.post('/trash')
def trash_items(request: Request, paths: list[str] = Form(...), delete_password: str = Form('')):
    _require_delete_password(request, delete_password)
    from app.services import file_management
    try:
        validated = file_store.validate_delete_items(paths)
    except (ValueError, OSError):
        raise HTTPException(400, '선택한 항목을 확인해주세요.') from None
    moved = []
    for index, path in enumerate(validated):
        try:
            moved.append({'path': path, 'id': file_management.trash(path)})
        except file_management.TrashCompletedError as exc:
            moved.append({'path': path, 'id': exc.token})
            return JSONResponse(status_code=207, content={'ok': False, 'moved': moved, 'failed': validated[index+1:], 'detail': '이동은 완료됐으나 저장 확인에 실패하여 나머지 이동을 중지했습니다. 목록을 확인해주세요.', 'redirect': '/files/tools'})
        except (ValueError, OSError):
            return JSONResponse(status_code=207, content={'ok': False, 'moved': moved, 'failed': validated[index:], 'detail': '일부 항목을 휴지통으로 이동하지 못했습니다. 목록을 확인해주세요.', 'redirect': '/files/tools'})
    return {'ok': True, 'moved': moved, 'redirect': '/files/tools'}


@router.post('/restore')
def restore_item(request: Request, item_id: str = Form(...), name: str = Form(''),
                 tools_form: str = Form(''), tools_page: str = Form('')):
    from app.services import file_management
    try:
        file_management.restore(item_id, name)
    except FileExistsError:
        status_code, detail = 409, '복원 위치에 같은 이름이 있습니다. 다른 이름으로 복원해주세요.'
    except (ValueError, OSError, KeyError):
        status_code, detail = 400, '항목이나 기존 상위 폴더를 확인해주세요.'
    else:
        return RedirectResponse('/files/tools', status_code=303)

    if tools_form != '1':
        raise HTTPException(status_code, detail)
    page = int(tools_page) if len(tools_page) <= 9 and tools_page.isascii() and tools_page.isdecimal() else 1
    return _file_tools_response(request, page=page, status_code=status_code, restore_retry={
        'detail': detail, 'item_id': item_id if len(item_id) == 32 else None, 'name': name[:255],
    })


def _bookmark_prefill(url, title):
    from app.services import news_bookmarks
    try:
        url, title = news_bookmarks.article_fields(url, title)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {'url': url, 'title': title}


def _bookmarks_page(request, q='', page=1, *, article=None, note='', error='', status_code=200):
    from app.services import news_bookmarks
    try:
        result = news_bookmarks.page(q=q, page=page)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return templates.TemplateResponse(
        request=request, name='news_bookmarks.html', status_code=status_code,
        headers={'Cache-Control': 'no-store'} if article else None,
        context={'portal_home_url': portal_home_url(request_host_from_headers(request.headers)),
                 'title': '개인 기사 보관함', 'bookmarks': result['items'], 'listing': result,
                 'article': article, 'article_note': note, 'article_error': error},
    )


@router.get('/bookmarks')
def bookmarks_home(request: Request, q: str = '', page: int = 1):
    _require_file_access(request)
    return _bookmarks_page(request, q, page)


@router.get('/bookmarks/prepare')
def prepare_bookmark(request: Request, url: str, title: str):
    article = _bookmark_prefill(url, title)
    if not _has_file_access(request):
        return _file_login_response(request, article=article)
    return _bookmarks_page(request, article=article)


@router.post('/bookmarks')
def save_bookmark(request: Request, url: str = Form(...), title: str = Form(...), note: str = Form(''),
                  from_news: str = Form('')):
    from app.services import news_bookmarks
    try:
        saved = news_bookmarks.save(url, title, note, create_only=from_news == '1')
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not saved:
        return _bookmarks_page(
            request, article=_bookmark_prefill(url, title), note=note, status_code=409,
            error='이미 보관한 기사입니다. 보관함 목록에서 기존 메모를 수정할 수 있습니다.',
        )
    return RedirectResponse('/files/bookmarks', status_code=303)


@router.post('/bookmarks/delete')
def delete_bookmark(bookmark_id: int = Form(...)):
    from app.services import news_bookmarks
    news_bookmarks.delete(bookmark_id)
    return RedirectResponse('/files/bookmarks', status_code=303)


@router.post('/trash/preview')
def preview_trash_purge(request: Request, item_id: str = Form(''), older_than_days: str = Form('')):
    from app.services import file_management
    try:
        preview = file_management.preview_purge(item_id=item_id or None, older_than_days=int(older_than_days) if older_than_days else None)
    except (ValueError, OSError):
        raise HTTPException(400, '휴지통 항목과 보관 일수를 확인해주세요.') from None
    return templates.TemplateResponse(request=request, name='file_tools.html', context={'request': request, 'portal_home_url': portal_home_url(request_host_from_headers(request.headers)), 'title': '휴지통 영구 삭제 미리보기', 'q': '', 'results': {'items': [], 'truncated': False}, 'trash_items': [], 'trash_page': None, 'purge_preview': preview})


@router.post('/trash/purge')
def purge_trash(request: Request, confirmation: str = Form(...), confirm: str = Form(''), delete_password: str = Form('')):
    if confirm != '영구 삭제':
        raise HTTPException(400, '영구 삭제 문구를 입력해 확인해주세요.')
    _require_delete_password(request, delete_password)
    from app.services import file_management
    try:
        result = file_management.confirm_purge(confirmation)
    except (ValueError, OSError):
        raise HTTPException(400, '미리보기가 만료되었거나 휴지통 내용이 변경되었습니다. 다시 확인해주세요.') from None
    try:
        append_security_event('trash_purged', count=len(result['deleted']), completed=result['ok'])
    except OSError:
        return JSONResponse(status_code=207, content={**result, 'ok': False, 'audit_recorded': False, 'detail': '삭제 결과는 완료 목록을 확인해주세요. 감사 기록 저장에 실패했습니다.'})
    if not result['ok']:
        return JSONResponse(status_code=207, content=result)
    return RedirectResponse('/files/tools', status_code=303)
