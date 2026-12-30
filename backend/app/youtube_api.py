"""Normalize read-only YouTube Data API results for TubeLens."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db
from .google_auth import GoogleError, google
from .utils import now_iso


def _duration(value: str) -> int | None:
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value)
    if not match:
        return None
    return sum(int(n or 0) * scale for n, scale in zip(match.groups(), (86400, 3600, 60, 1)))


async def videos(ids: list[str]) -> list[dict[str, Any]]:
    if not ids:
        return []
    result = await google.api("videos", part="snippet,contentDetails,statistics", id=",".join(ids))
    indexed = {}
    for item in result.get("items", []):
        snippet = item["snippet"]
        details = item.get("contentDetails", {})
        vid = item["id"]
        views = item.get("statistics", {}).get("viewCount")
        indexed[vid] = {
            "id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": snippet["title"],
            "channel": snippet.get("channelTitle", ""), "channel_id": snippet.get("channelId", ""),
            "description": snippet.get("description", ""), "duration": _duration(details.get("duration", "")),
            "view_count": int(views) if views is not None else None,
            "upload_date": snippet.get("publishedAt", "")[:10].replace("-", ""),
            "thumbnails": list(snippet.get("thumbnails", {}).values()),
            "live_status": {"live": "is_live", "upcoming": "is_upcoming"}.get(snippet.get("liveBroadcastContent")),
            "caption_available": details.get("caption") == "true",
        }
    return [indexed[vid] for vid in ids if vid in indexed]


async def search(query: str, limit: int, order: str = "relevance", days: int = 0) -> list[dict]:
    params = {"part": "snippet", "q": query, "type": "video", "maxResults": min(limit, 50), "order": order}
    if days > 0:
        params["publishedAfter"] = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = await google.api("search", **params)
    ids = [item["id"]["videoId"] for item in result.get("items", []) if item.get("id", {}).get("videoId")]
    return await videos(list(dict.fromkeys(ids)))


async def channels() -> list[dict]:
    """Replace only the Google cache, and only after all pages have arrived."""
    params = {"part": "snippet", "mine": "true", "maxResults": 50}
    found = {}
    seen = set()
    generation = google.generation
    while True:
        page = await google.api("subscriptions", **params)
        for item in page.get("items", []):
            snippet = item["snippet"]
            cid = snippet.get("resourceId", {}).get("channelId")
            if cid:
                images = snippet.get("thumbnails", {})
                image = images.get("medium") or images.get("default") or {}
                found[cid] = {"channel_id": cid, "title": snippet["title"], "thumbnail": image.get("url", "")}
        token = page.get("nextPageToken")
        if not token:
            break
        if token in seen:
            raise GoogleError("Google 订阅分页异常，保留原有列表。")
        seen.add(token)
        params["pageToken"] = token
    if generation != google.generation:
        raise GoogleError("授权已变化，请重新读取。")
    with db.connection() as conn:
        enabled = dict(conn.execute("SELECT channel_id,enabled FROM google_channels"))
        conn.execute("DELETE FROM google_channels")
        conn.executemany(
            "INSERT INTO google_channels(channel_id,title,thumbnail,enabled,synced_at) VALUES(?,?,?,?,?)",
            [(cid, ch["title"], ch["thumbnail"], enabled.get(cid, 1), now_iso()) for cid, ch in found.items()],
        )
    return list(found.values())
