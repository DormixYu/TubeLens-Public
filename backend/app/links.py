"""Manual YouTube link import: parse URLs, preview metadata, insert into library."""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import db, discovery, youtube_api
from .google_auth import google, GoogleError
from .settings_store import get_settings
from .utils import fmt_upload_date, now_iso

_YT_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
_SHORT_HOSTS = {"youtu.be", "www.youtu.be"}
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_URL_IN_TEXT_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be|youtube-nocookie\.com)/[^\s<>\"'，。；、）)]+",
    re.IGNORECASE,
)


class LinkError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def extract_youtube_id(url: str) -> str | None:
    """Return the 11-char YouTube video id from common URL forms (or a bare id)."""
    raw = (url or "").strip()
    if not raw:
        return None
    if _ID_RE.match(raw):
        return raw
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "https://" + raw
    try:
        parsed = urlparse(raw)
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    vid: str | None = None
    if host in _SHORT_HOSTS:
        vid = path.strip("/").split("/")[0]
    elif host in _YT_HOSTS:
        if path.startswith("/watch"):
            vid = (parse_qs(parsed.query).get("v") or [None])[0]
        elif path.startswith("/shorts/") or path.startswith("/live/") or path.startswith("/embed/") or path.startswith("/v/"):
            parts = path.strip("/").split("/")
            vid = parts[1] if len(parts) > 1 else None
    if vid and _ID_RE.match(vid):
        return vid
    return None


def find_youtube_url(text: str) -> str | None:
    """Extract the first YouTube URL from arbitrary clipboard text."""
    raw = (text or "").strip()
    if not raw:
        return None
    if extract_youtube_id(raw):
        return raw
    for m in _URL_IN_TEXT_RE.finditer(raw):
        candidate = m.group(0).rstrip(".,;!?")
        if extract_youtube_id(candidate):
            return candidate
    return None


def canonical_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _subtitle_langs(meta: dict[str, Any]) -> tuple[list[str], list[str]]:
    manual = sorted((meta.get("subtitles") or {}).keys())
    auto = sorted((meta.get("automatic_captions") or {}).keys())
    return manual, auto


def _existing_video(video_id: str) -> dict[str, Any] | None:
    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        return None
    d = db.video_to_dict(row)
    return {
        "video_id": d["video_id"],
        "title": d.get("title"),
        "status": d.get("status"),
        "phase": None,
        "has_source": bool(d.get("source_video")),
        "has_translation": bool(d.get("translated_srt")),
        "has_embedded": bool(d.get("embedded_video")),
        "in_library": True,
    }


def _preview_from_meta(video_id: str, meta: dict[str, Any]) -> dict[str, Any]:
    thumbs = meta.get("thumbnails") or []
    thumb = discovery._best_thumbnail({"thumbnails": thumbs, "id": video_id})
    manual, auto = _subtitle_langs(meta)
    upload = meta.get("upload_date")
    return {
        "video_id": video_id,
        "url": canonical_url(video_id),
        "title": meta.get("title") or video_id,
        "channel": meta.get("channel") or meta.get("uploader") or "",
        "channel_id": meta.get("channel_id"),
        "duration": meta.get("duration"),
        "view_count": meta.get("view_count"),
        "thumbnail": thumb,
        "upload_date": upload,
        "upload_date_label": fmt_upload_date(upload) if upload else "",
        "description": (meta.get("description") or "")[:4000],
        "manual_sub_langs": manual,
        "auto_sub_langs": auto,
        "live_status": meta.get("live_status"),
        "existing": _existing_video(video_id),
    }


async def preview_link(url: str, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    vid = extract_youtube_id(url)
    if not vid:
        raise LinkError("这不是有效的 YouTube 视频链接。支持 watch、youtu.be、shorts、live 链接或 11 位视频 ID。")
    existing = _existing_video(vid)
    settings = settings or get_settings(include_secret=True)
    try:
        if google.connected:
            results = await youtube_api.videos([vid])
            if not results:
                raise GoogleError("Google 未返回该视频，请检查可见性和链接。")
            return {**_preview_from_meta(vid, results[0]), "metadata_warning": "字幕类型将在下载时确认"}
        meta = await discovery.fetch_video_metadata(canonical_url(vid), settings)
    except (discovery.ScanError, GoogleError) as exc:
        # Already in library: return stored info even if metadata fetch fails.
        if existing:
            row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (vid,))
            d = db.video_to_dict(row) if row else {}
            return {
                "video_id": vid,
                "url": canonical_url(vid),
                "title": d.get("title") or vid,
                "channel": d.get("channel") or "",
                "duration": d.get("duration"),
                "view_count": d.get("view_count"),
                "thumbnail": d.get("thumbnail_url"),
                "upload_date": d.get("upload_date"),
                "upload_date_label": fmt_upload_date(d.get("upload_date")) if d.get("upload_date") else "",
                "description": d.get("description") or "",
                "manual_sub_langs": [],
                "auto_sub_langs": [],
                "existing": existing,
                "metadata_warning": str(exc),
            }
        raise LinkError(str(exc))
    preview = _preview_from_meta(vid, meta)
    return preview


async def import_link(
    url: str,
    topic_id: int | None = None,
    settings: dict[str, Any] | None = None,
    preview: dict[str, Any] | None = None,
) -> dict[str, Any]:
    vid = extract_youtube_id(url)
    if not vid:
        raise LinkError("这不是有效的 YouTube 视频链接。")
    preview = preview or await preview_link(url, settings)
    topic_name = "手动导入"
    if topic_id:
        trow = db.query_one("SELECT id, name FROM topics WHERE id = ?", (topic_id,))
        if trow:
            topic_name = trow["name"]
        else:
            topic_id = None
    existing = db.query_one("SELECT * FROM videos WHERE video_id = ?", (vid,))
    created = False
    if not existing:
        ts = now_iso()
        db.execute(
            """INSERT INTO videos(video_id, topic_id, topic_name, title, channel, channel_id, duration,
               view_count, thumbnail_url, description, upload_date, url, status, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                vid, topic_id, topic_name, preview.get("title") or vid, preview.get("channel"),
                preview.get("channel_id"), preview.get("duration"), preview.get("view_count"),
                preview.get("thumbnail"), preview.get("description") or "", preview.get("upload_date"),
                preview.get("url") or canonical_url(vid), "queued", ts, ts,
            ),
        )
        created = True
    else:
        db.execute(
            "UPDATE videos SET error=NULL, updated_at=? WHERE video_id=?", (now_iso(), vid)
        )
    return {"video_id": vid, "created": created, "preview": preview}


def is_playlist_url(url: str) -> bool:
    """True when the URL points at a playlist (list=...) rather than a single video."""
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        if parsed.hostname not in _YT_HOSTS | _SHORT_HOSTS or parsed.scheme not in ("http", "https"):
            return False
        q = parse_qs(parsed.query)
    except Exception:
        return False
    return bool(q.get("list"))


async def expand_playlist(url: str, settings: dict[str, Any] | None = None, limit: int = 50) -> dict[str, Any]:
    """Expand a playlist URL into the individual video URLs it contains."""
    import json

    from . import config

    settings = settings or get_settings(include_secret=True)
    cmd = config.ytdlp_cmd() + discovery.ytdlp_common_args(settings) + [
        "--flat-playlist",
        "--playlist-end",
        str(max(1, min(limit, 200))),
        "--dump-single-json",
        "--no-warnings",
        url,
    ]
    try:
        rc, out, err = await discovery._run_cmd(cmd, timeout=90)
    except Exception as exc:
        raise LinkError(f"读取播放列表失败：{exc}") from exc
    if rc != 0 or not out:
        raise LinkError(f"读取播放列表失败：{err[:200]}")
    try:
        data = json.loads(out)
    except Exception as exc:
        raise LinkError(f"播放列表解析失败：{exc}") from exc

    urls: list[str] = []
    for entry in data.get("entries") or []:
        if not entry:
            continue
        vid = str(entry.get("id") or "").strip()
        if _ID_RE.match(vid):
            u = canonical_url(vid)
            if u not in urls:
                urls.append(u)
    if not urls:
        raise LinkError("这个播放列表里没有可导入的视频。")
    return {"playlist": True, "title": str(data.get("title") or ""), "urls": urls}
