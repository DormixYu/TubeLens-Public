"""YouTube subscriptions: read the channels a signed-in account follows and turn
their recent uploads into 「今日片单」 candidates.

* Channel list: https://www.youtube.com/feed/channels (needs login cookies).
* Recent uploads: each channel's public RSS feed (no cookies, ~15 latest videos).
* Candidates land in a dedicated topic of kind='subscriptions' (「关注的频道」),
  which the scheduler syncs like any other topic.
"""
from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

from . import youtube_api
from .google_auth import GoogleError, google
from . import cookies, db
from .utils import json_dumps, now_iso

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SUBSCRIPTION_TOPIC_NAME = "关注的频道"


class SubscriptionError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def http_get(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    proxy: str | None = None,
    timeout: float = 15.0,
    ua: str = _UA,
) -> tuple[int, str]:
    """Blocking HTTP GET built on urllib (the same stack yt-dlp uses, so it behaves
    identically in the packaged app). Returns (status_code, body); network errors raise OSError.
    """
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Connection": "close",
        **(headers or {}),
    })
    proxy = (proxy or "").strip()
    # Like yt-dlp: explicit proxy from settings wins, otherwise honour the process env proxies.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else None)
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""


def http_post(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    proxy: str | None = None,
    timeout: float = 20.0,
    ua: str = _UA,
) -> tuple[int, str]:
    """Blocking JSON POST on the same urllib stack as ``http_get``."""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": ua,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Connection": "close",
            **(headers or {}),
        },
        method="POST",
    )
    proxy = (proxy or "").strip()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy} if proxy else None)
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""


def _proxy_of(settings: dict[str, Any]) -> str | None:
    return str(((settings.get("download") or {}).get("proxy") or "")).strip() or None


def _walk(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v)


def _text_of(node: Any) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, dict):
        if isinstance(node.get("simpleText"), str):
            return node["simpleText"]
        runs = node.get("runs")
        if isinstance(runs, list):
            return "".join(str(r.get("text") or "") for r in runs if isinstance(r, dict))
        if isinstance(node.get("content"), str):
            return node["content"]
    return ""


def parse_channels_from_data(data: Any) -> list[dict[str, Any]]:
    """Extract subscribed channels from a decoded ytInitialData / innertube payload."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in _walk(data):
        for key in ("gridChannelRenderer", "channelRenderer"):
            ch = node.get(key)
            if not isinstance(ch, dict):
                continue
            cid = ch.get("channelId")
            if not cid or cid in seen:
                continue
            seen.add(cid)
            thumb = ""
            th = ch.get("thumbnail")
            if isinstance(th, dict):
                thumbs = th.get("thumbnails") or []
                if thumbs and isinstance(thumbs[-1], dict):
                    thumb = str(thumbs[-1].get("url") or "")
            out.append({
                "channel_id": cid,
                "title": _text_of(ch.get("title")) or cid,
                "thumbnail": thumb,
                "subscriber_text": _text_of(ch.get("subscriberCountText")) or _text_of(ch.get("videoCountText")),
                "video_count_text": _text_of(ch.get("videoCountText")),
            })
    return out


def parse_channels_from_html_fallback(html: str) -> list[dict[str, Any]]:
    """Last-resort extraction when the page carries channel data without ytInitialData."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in re.finditer(r'"channelId":"(UC[\w-]{22})".{0,400}?"title":\{"runs":\[\{"text":"([^"]{1,80})"', html or "", re.S):
        cid, title = m.group(1), m.group(2)
        if cid in seen:
            continue
        seen.add(cid)
        out.append({
            "channel_id": cid,
            "title": title,
            "thumbnail": "",
            "subscriber_text": "",
            "video_count_text": "",
        })
    return out


def parse_channels_from_feed(html: str) -> list[dict[str, Any]]:
    """Extract subscribed channels from the ytInitialData embedded in /feed/channels."""
    m = re.search(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", html or "", re.S)
    if not m:
        m = re.search(r'ytInitialData"\]\s*=\s*(\{.*?\});', html or "", re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in _walk(data):
        for key in ("gridChannelRenderer", "channelRenderer"):
            ch = node.get(key)
            if not isinstance(ch, dict):
                continue
            cid = ch.get("channelId")
            if not cid or cid in seen:
                continue
            seen.add(cid)
            thumb = ""
            th = ch.get("thumbnail")
            if isinstance(th, dict):
                thumbs = th.get("thumbnails") or []
                if thumbs and isinstance(thumbs[-1], dict):
                    thumb = str(thumbs[-1].get("url") or "")
            out.append({
                "channel_id": cid,
                "title": _text_of(ch.get("title")) or cid,
                "thumbnail": thumb,
                "subscriber_text": _text_of(ch.get("subscriberCountText")) or _text_of(ch.get("videoCountText")),
                "video_count_text": _text_of(ch.get("videoCountText")),
            })
    return out


def parse_rss_uploads(xml_text: str, channel_id: str = "") -> list[dict[str, Any]]:
    """Parse a YouTube channel RSS feed (latest ~15 uploads, newest first)."""
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }
    try:
        root = ET.fromstring(xml_text or "")
    except Exception:
        return []
    author = root.find("atom:author/atom:name", ns)
    channel_title = (author.text or "").strip() if author is not None else ""
    out: list[dict[str, Any]] = []
    for entry in root.findall("atom:entry", ns):
        vid = (entry.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
        if not vid:
            continue
        title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
        published = (entry.findtext("atom:published", default="", namespaces=ns) or "").strip()
        views = None
        views_el = entry.find("media:group/media:community/media:statistics", ns)
        if views_el is not None:
            try:
                views = int(views_el.attrib.get("views") or 0)
            except Exception:
                views = None
        thumb = ""
        t_el = entry.find("media:group/media:thumbnail", ns)
        if t_el is not None:
            thumb = t_el.attrib.get("url") or ""
        out.append({
            "video_id": vid,
            "title": title,
            "published": published,
            "view_count": views,
            "thumbnail": thumb or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "channel_id": channel_id,
            "channel": channel_title,
            "upload_date": published[:10].replace("-", "") if len(published) >= 10 else None,
        })
    return out


def _has_login(header: str) -> bool:
    names = {part.split("=", 1)[0].strip() for part in header.split(";") if "=" in part}
    return bool(names & {"SID", "__Secure-1PSID", "__Secure-3PSID", "LOGIN_INFO", "__Secure-1PSIDTS"})


def _fetch_channels_via_ytdlp(settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Read the subscriptions feed with yt-dlp, which handles consent and innertube."""
    import json
    import subprocess
    from pathlib import Path

    from . import config

    cookie_file = ""
    d = settings.get("download") or {}
    if d.get("cookies_mode") == "file" and d.get("cookies_file"):
        p = Path(str(d["cookies_file"])).expanduser()
        if p.exists():
            cookie_file = str(p)
    if not cookie_file:
        managed = config.cookies_file_path()
        if managed.exists():
            cookie_file = str(managed)

    cmd = config.ytdlp_cmd() + ["--flat-playlist", "--dump-single-json", "--no-warnings", "--ignore-errors"]
    if cookie_file:
        cmd += ["--cookies", cookie_file]
    proxy = _proxy_of(settings)
    if proxy:
        cmd += ["--proxy", proxy]
    cmd.append("https://www.youtube.com/feed/channels")

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180, env=config.ytdlp_env())
    raw = (proc.stdout or "").strip()
    if not raw:
        raise RuntimeError((proc.stderr or "yt-dlp 没有输出")[-300:])
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError("yt-dlp 没有返回订阅数据（通常是 Cookies 登录态失效）")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for e in data.get("entries") or []:
        if not isinstance(e, dict):
            continue
        cid = str(e.get("channel_id") or e.get("uploader_id") or "")
        if not cid:
            m = re.search(r"/channel/(UC[\w-]{22})", str(e.get("url") or e.get("webpage_url") or ""))
            cid = m.group(1) if m else ""
        if not cid.startswith("UC") or cid in seen:
            continue
        seen.add(cid)
        thumbs = e.get("thumbnails") or []
        out.append({
            "channel_id": cid,
            "title": str(e.get("channel") or e.get("uploader") or e.get("title") or cid),
            "thumbnail": str(thumbs[-1].get("url") or "") if thumbs and isinstance(thumbs[-1], dict) else "",
            "subscriber_text": "",
            "video_count_text": "",
        })
    return out


async def fetch_subscribed_channels(settings: dict[str, Any]) -> list[dict[str, Any]]:
    """Fetch the account's subscribed channels.

    Tries the /feed/channels page first, then the innertube browse endpoint, then a
    regex fallback, so a single page-shape change does not break the feature.
    """
    if google.connected:
        try:
            return await youtube_api.channels()
        except GoogleError as exc:
            raise SubscriptionError(str(exc)) from exc
    try:
        header = cookies.youtube_cookie_header(settings)
    except cookies.CookieError as exc:
        raise SubscriptionError(exc.message) from exc
    if not _has_login(header):
        raise SubscriptionError("Cookies 里没有 YouTube 登录态，无法读取关注的频道。请先在浏览器登录 YouTube 后重新一键读取 Cookies。")
    proxy = _proxy_of(settings)

    html = ""
    try:
        status, html = await asyncio.to_thread(
            http_get, "https://www.youtube.com/feed/channels",
            headers={
                "Cookie": f"{header}; CONSENT=YES+cb.20210328-17-p0.en+FX+999; SOCS=CAISNQgDEitib3FfaWRlbnRpdHlmcm9udGVuZHVpc2VydmVyXzIwMjMxODI5LjA3X3AxGgJlbiACGgYIgJnPpwY",
                "X-Goog-Visitor-Id": "",
            },
            proxy=proxy, timeout=20.0,
        )
    except Exception as exc:
        status = 0
        html = ""
        network_error = f"访问 YouTube 失败：{type(exc).__name__} {exc}".strip()
    else:
        network_error = ""
    if status and status != 200:
        raise SubscriptionError(f"YouTube 返回 HTTP {status}，请检查网络或 Cookies。")

    channels: list[dict[str, Any]] = []
    try:
        channels = await asyncio.to_thread(_fetch_channels_via_ytdlp, settings)
    except Exception as exc:
        channels = []
        ytdlp_error = f"{type(exc).__name__}: {str(exc)[:120]}"
    else:
        ytdlp_error = ""
    if not channels:
        channels = parse_channels_from_feed(html) if html else []
    if not channels:
        # innertube browse endpoint (JSON, more stable than the HTML page)
        try:
            st, body = await asyncio.to_thread(
                http_post,
                "https://www.youtube.com/youtubei/v1/browse?prettyPrint=false",
                payload={
                    "context": {
                        "client": {
                            "clientName": "WEB",
                            "clientVersion": "2.20250101.00.00",
                            "hl": "zh-CN",
                            "gl": "US",
                        }
                    },
                    "browseId": "FEchannels",
                },
                headers={"Cookie": header, "Origin": "https://www.youtube.com", "X-YouTube-Client-Name": "1", "X-YouTube-Client-Version": "2.20250101.00.00"},
                proxy=proxy,
                timeout=25.0,
            )
            if st == 200 and body:
                try:
                    channels = parse_channels_from_data(json.loads(body))
                except Exception:
                    channels = []
        except Exception:
            channels = []
    if not channels and html:
        channels = parse_channels_from_html_fallback(html)
    if not channels:
        if network_error:
            raise SubscriptionError(network_error)
        signed_out = ('"LOGGED_IN":false' in html) or ("Sign in" in html) or ("accounts.google.com/ServiceLogin" in html)
        consent_page = ("consent.youtube.com" in html) or ("Before you continue" in html) or ("继续前往" in html)
        if consent_page:
            raise SubscriptionError("YouTube 返回的是隐私同意页：请点击「全部接受」后重试，或重新导出 Cookies。")
        if signed_out:
            raise SubscriptionError(
                "Cookies 登录态已失效：YouTube 返回的是未登录页面。请在浏览器重新登录 YouTube，"
                "然后到「设置 → 下载与 Cookies」重新读取（或用终端导出）Cookies。"
            )
        title_m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.S | re.I)
        hint = f"页面标题「{(title_m.group(1).strip()[:60] if title_m else '?')}」，{len(html or '')} 字节"
        extra = f"；yt-dlp：{ytdlp_error}" if ytdlp_error else ""
        raise SubscriptionError(
            f"没有读取到关注的频道（{hint}{extra}）。通常是 Cookies 登录态失效："
            "请在浏览器重新登录 YouTube，再到「设置 → 下载与 Cookies」重新读取或用终端导出 Cookies。"
        )
    ts = now_iso()
    with db.connection() as conn:
        for ch in channels:
            conn.execute(
                """INSERT INTO subscriptions(channel_id, title, thumbnail, subscriber_text, video_count_text, enabled, synced_at)
                   VALUES(?,?,?,?,?,1,?)
                   ON CONFLICT(channel_id) DO UPDATE SET title=excluded.title, thumbnail=excluded.thumbnail,
                     subscriber_text=excluded.subscriber_text, video_count_text=excluded.video_count_text, synced_at=excluded.synced_at""",
                (ch["channel_id"], ch["title"], ch["thumbnail"], ch["subscriber_text"], ch["video_count_text"], ts),
            )
    return channels


def channel_table() -> str:
    return "google_channels" if google.connected else "subscriptions"


def list_subscriptions() -> list[dict[str, Any]]:
    rows = db.query_all(f"SELECT * FROM {channel_table()} ORDER BY enabled DESC, title COLLATE NOCASE ASC")
    out = []
    for r in rows:
        d = dict(r)
        d["enabled"] = bool(d["enabled"])
        out.append(d)
    return out


def ensure_subscription_topic() -> dict[str, Any]:
    row = db.query_one("SELECT * FROM topics WHERE kind='subscriptions' ORDER BY id LIMIT 1")
    if row:
        return db.topic_to_dict(row)
    ts = now_iso()
    tid = db.execute(
        """INSERT INTO topics(name, brief, keywords, exclude_keywords, min_duration, max_duration, min_views,
           upload_within_days, max_results, sort_by, enabled, auto_scan, scan_interval_minutes, is_sample, kind, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            SUBSCRIPTION_TOPIC_NAME,
            "来自你在 YouTube 关注的频道的近期更新，按发布时间排序。",
            json_dumps([]), json_dumps([]), 0, 14400, 0, 14, 30, "date", 1, 1, 240, 0, "subscriptions", ts, ts,
        ),
    )
    return db.topic_to_dict(db.query_one("SELECT * FROM topics WHERE id=?", (tid,)))


async def sync_subscriptions(
    settings: dict[str, Any] | None = None,
    *,
    within_days: int | None = None,
    max_total: int | None = None,
    max_per_channel: int = 3,
) -> dict[str, Any]:
    """Pull recent uploads of enabled subscriptions into the 「关注的频道」 topic."""
    from .settings_store import get_settings

    settings = settings or get_settings(include_secret=True)
    topic = ensure_subscription_topic()
    generation = google.generation
    subs = [s for s in list_subscriptions() if s["enabled"]]
    if not subs:
        raise SubscriptionError("还没有关注频道数据：请先点击「读取关注频道」（Google 授权或 Cookies）。")
    window = int(within_days if within_days is not None else (topic.get("upload_within_days") or 14))
    cap = int(max_total if max_total is not None else (topic.get("max_results") or 30))
    now = datetime.now(timezone.utc)
    sem = asyncio.Semaphore(6)
    errors: list[str] = []
    per_channel: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    proxy = _proxy_of(settings)

    async def fetch(ch: dict[str, Any]) -> None:
        async with sem:
            try:
                status, xml_text = await asyncio.to_thread(
                    http_get, "https://www.youtube.com/feeds/videos.xml",
                    params={"channel_id": ch["channel_id"]}, proxy=proxy, timeout=12.0,
                )
                if status != 200:
                    errors.append(f"{ch['title']}: HTTP {status}")
                    return
                per_channel.append((ch, parse_rss_uploads(xml_text, ch["channel_id"])))
            except Exception as exc:
                errors.append(f"{ch['title']}: {type(exc).__name__}")

    await asyncio.gather(*(fetch(c) for c in subs))

    if generation != google.generation:
        raise SubscriptionError("Google 连接已变更，请重新同步。")
    fresh: list[dict[str, Any]] = []
    for ch, vids in per_channel:
        kept = 0
        for v in vids:  # newest first
            if kept >= max_per_channel:
                break
            days: int | None = None
            if v.get("published"):
                try:
                    dt = datetime.fromisoformat(v["published"].replace("Z", "+00:00"))
                    days = max(0, (now - dt).days)
                except Exception:
                    days = None
            if window > 0 and days is not None and days > window:
                continue
            if not v.get("channel"):
                v["channel"] = ch["title"]
            v["_days"] = days
            fresh.append(v)
            kept += 1
    fresh.sort(key=lambda v: v.get("published") or "", reverse=True)

    ts = now_iso()
    added = existing = 0
    scanned = 0
    with db.connection() as conn:
        for v in fresh:
            if added >= cap:
                break
            scanned += 1
            vid = v["video_id"]
            if conn.execute("SELECT id FROM candidates WHERE topic_id=? AND video_id=?", (topic["id"], vid)).fetchone():
                existing += 1
                continue
            if conn.execute("SELECT 1 FROM seen_videos WHERE video_id=?", (vid,)).fetchone():
                continue
            days = v.get("_days")
            fresh_reason = "今天发布" if days == 0 else (f"{days} 天前发布" if days is not None else "近期更新")
            score = round(max(0.0, 96.0 - (days or 0) * 2.0), 1)
            reasons = [f"来自你关注的频道「{v.get('channel') or ''}」", fresh_reason]
            cursor = conn.execute(
                """INSERT OR IGNORE INTO candidates(topic_id, video_id, title, channel, channel_id, duration,
                   view_count, thumbnail_url, url, description, upload_date, score, reasons, status, enriched,
                   raw_json, discovered_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    topic["id"], vid, v.get("title") or vid, v.get("channel"), v.get("channel_id"), None,
                    v.get("view_count"), v.get("thumbnail"), f"https://www.youtube.com/watch?v={vid}", "",
                    v.get("upload_date"), score, json_dumps(reasons), "inbox", 0,
                    json_dumps({"source": "subscriptions", "published": v.get("published")}), ts,
                ),
            )
            if cursor.rowcount:
                added += 1
        conn.execute("UPDATE topics SET last_scan_at=?, updated_at=? WHERE id=?", (ts, ts, topic["id"]))
    return {
        "topic_id": topic["id"],
        "topic_name": topic["name"],
        "kind": "subscriptions",
        "queries": [],
        "channels": len(subs),
        "scanned": scanned,
        "added": added,
        "existing": existing,
        "enriched": 0,
        "warning": (f"{len(errors)} 个频道读取失败：{errors[0]}" if errors else None),
        "errors": errors[:5],
    }
