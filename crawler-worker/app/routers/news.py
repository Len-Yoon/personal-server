from __future__ import annotations

from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from app.services import news_archive
from app.services.datetime_format import format_news_datetime
from app.services.host_urls import portal_home_url, request_host_from_headers
from app.services.news_archive import (
    collect_korean_news,
    get_korean_categories,
    list_recent_news,
)
from app.services.news_collection_status import NewsCollectionStatusStore


router = APIRouter()
templates = Jinja2Templates(directory="app/templates")
templates.env.filters["news_datetime"] = format_news_datetime


def _portal_home_url(request: Request) -> str:
    return portal_home_url(request_host_from_headers(request.headers))


def _category_limit(category: str) -> int:
    return 24


_COLLECTION_STATUS_API_KEYS = (
    "initialized",
    "last_attempt_at",
    "last_success_at",
    "consecutive_failures",
)


def _collection_status_snapshot() -> dict:
    snapshot = NewsCollectionStatusStore().snapshot()
    return {key: snapshot[key] for key in _COLLECTION_STATUS_API_KEYS}


def _collection_status_for_home(snapshot: dict) -> dict:
    last_success_at = snapshot.get("last_success_at")
    consecutive_failures = snapshot.get("consecutive_failures", 0)
    last_success_display = format_news_datetime(last_success_at)

    if consecutive_failures:
        status_message = f"최근 수집 실패 {consecutive_failures}회"
    elif not last_success_display:
        status_message = "성공 기록 없음"
    else:
        status_message = "최근 수집 정상"

    return {
        "last_success_display": last_success_display or "성공 기록 없음",
        "status_message": status_message,
    }


templates.env.globals["portal_home_url"] = _portal_home_url


@router.get("/")
def home(request: Request):
    collection_status = _collection_status_for_home(_collection_status_snapshot())
    return templates.TemplateResponse(
        request=request, name="home.html",
        context={
            "request": request,
            "title": "뉴스 허브",
            "categories": get_korean_categories(),
            "collection_status": collection_status,
        },
    )


@router.get("/saved")
def recent_news_page(
    request: Request,
    q: str = Query(default=""),
    selected_date: date | None = Query(default=None, alias="date"),
    page: int = Query(default=1, ge=1),
):
    page_size = 50
    recent_news = list_recent_news(
        query=q,
        limit=page_size + 1,
        offset=(page - 1) * page_size,
        korean_only=True,
        today_only=False,
        collected_on=selected_date,
        sort_by_collected=True,
    )
    has_next = len(recent_news) > page_size
    def page_url(target: int) -> str:
        params = {"page": target}
        if q:
            params["q"] = q
        if selected_date:
            params["date"] = selected_date.isoformat()
        return "/saved?" + urlencode(params)

    return templates.TemplateResponse(
        request=request, name="saved.html",
        context={
            "request": request,
            "title": "보관 뉴스",
            "retention_days": news_archive.RETENTION_DAYS,
            "recent_news": recent_news[:page_size],
            "query": q,
            "selected_date": selected_date.isoformat() if selected_date else "",
            "page": page,
            "previous_url": page_url(page - 1) if page > 1 else "",
            "next_url": page_url(page + 1) if has_next else "",
        },
    )


@router.get("/category")
def category_page(
    request: Request,
    category: str = Query(default="KR_WORLD"),
    refresh: bool = Query(default=False),
):
    result = collect_korean_news(
        category=category,
        limit=_category_limit(category),
        force_refresh=refresh,
    )

    return templates.TemplateResponse(
        request=request, name="search.html",
        context={
            "request": request,
            "title": result["label"],
            "result": result,
            "categories": get_korean_categories(),
            "category_path": "/category",
            "refresh_url": f"/category?category={result['category']}&refresh=true",
        },
    )


@router.get("/news")
def korean_news_home():
    return RedirectResponse(url="/", status_code=307)


def _category_code(category: str) -> str:
    requested = category.upper()
    return next((entry["code"] for entry in get_korean_categories() if entry["code"] == requested), "KR_WORLD")


@router.get("/news/category")
def korean_category_page(
    category: str = Query(default="KR_WORLD"),
    refresh: bool = Query(default=False),
):
    query = f"/category?category={_category_code(category)}"
    if refresh:
        query += "&refresh=true"
    return RedirectResponse(
        url=query,
        status_code=307,
    )


@router.get("/api/category")
def category_api(
    category: str = Query(default="KR_WORLD"),
    refresh: bool = Query(default=False),
):
    return collect_korean_news(
        category=category,
        limit=_category_limit(category),
        force_refresh=refresh,
    )


@router.get("/api/collection-status")
def collection_status_api():
    return _collection_status_snapshot()


@router.get("/news/api/category")
def korean_category_api(
    category: str = Query(default="KR_WORLD"),
    refresh: bool = Query(default=False),
):
    return RedirectResponse(
        url=f"/api/category?category={_category_code(category)}&refresh={'true' if refresh else 'false'}",
        status_code=307,
    )


@router.get("/api/search")
def search_api(q: str = Query(default=""), limit: int = Query(default=5, ge=1, le=20)):
    recent_news = list_recent_news(
        query=q,
        limit=limit,
        korean_only=True,
        today_only=True,
    )
    return {
        "results": [
            {
                "title": item.get("title_ko") or item.get("title", "뉴스"),
                "description": item.get("summary") or item.get("source", ""),
                "snippet": " · ".join(
                    part
                    for part in [
                        item.get("category", ""),
                        item.get("source", ""),
                        item.get("published_at", ""),
                    ]
                    if part
                ),
                "meta": " · ".join(
                    part
                    for part in [item.get("category", ""), item.get("collected_at", "")]
                    if part
                ),
                "url": item.get("url", "#"),
            }
            for item in recent_news
        ]
    }
