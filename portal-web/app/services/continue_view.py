import asyncio
import json
import os
import re
from urllib.parse import urlsplit

import httpx

from app.services.global_search import _endpoint

UNAVAILABLE = {"items": (), "available": False}
MAX_RESPONSE_BYTES = 32 * 1024


async def load_resume_items() -> tuple[dict, dict]:
    token = os.getenv("PORTAL_CONTINUE_TOKEN", "")
    if "HA_PG_CONFIG" in os.environ or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        return UNAVAILABLE, UNAVAILABLE
    async with httpx.AsyncClient(
        timeout=1.2, trust_env=False, headers={"Authorization": f"Bearer {token}"},
    ) as client:
        books, videos = await asyncio.gather(
            _load_items(client, "books", 1, ("id", "current_page", "progress_percent"), ("title", "current_chapter")),
            _load_items(client, "youtube", 3, ("id", "video_id"), ("title", "video_title")),
        )
        return books, videos


async def _load_items(client, source, limit, numbers, texts):
    try:
        upstream = urlsplit(_endpoint(source))
        url = upstream._replace(path="/api/continue", query="", fragment="").geturl()
        async with asyncio.timeout(1.5), client.stream("GET", url) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=4096):
                if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise ValueError("continuation payload too large")
                data.extend(chunk)
        items = json.loads(data)["items"]
        if not isinstance(items, list) or len(items) > limit:
            raise ValueError("invalid continuation payload")
        for item in items:
            if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] < 1:
                raise ValueError("invalid continuation id")
            if any(type(item.get(key)) is not int or item[key] < 0 for key in numbers):
                raise ValueError("invalid continuation number")
            if source == "youtube" and item["video_id"] == 0:
                raise ValueError("invalid video id")
            if any(not isinstance(item.get(key), str) for key in texts):
                raise ValueError("invalid continuation text")
        return {"items": items, "available": True}
    except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError):
        return UNAVAILABLE
