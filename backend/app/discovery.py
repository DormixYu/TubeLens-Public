"""Topic-based YouTube discovery via yt-dlp search with heuristic ranking."""
from __future__ import annotations

import asyncio
import json
import math
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from . import config, db, youtube_api
from .google_auth import GoogleError, google
from .settings_store import cookies_configured, get_settings
from .utils import stop_process, format_duration, format_views, json_dumps, now_iso

STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "your", "you", "about",
    "into", "how", "why", "what", "best", "top", "new", "video", "videos",
    "official", "music", "feat", "ft", "mv", "live", "full", "part", "hd", "4k",
}

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+")
_WORD_RE = re.compile(r"[a-z0-9]{3,}")


def _title_tokens(text: str) -> list[str]:
    """Tokens used for taste matching: latin words (>=3 chars) + CJK bigrams."""
    low = (text or "").lower()
    tokens = [w for w in _WORD_RE.findall(low) if w not in STOPWORDS and not w.isdigit()]
    for run in _CJK_RE.findall(low):
        if len(run) >= 2:
            tokens += [run[i:i + 2] for i in range(len(run) - 1)]
    return tokens


def build_taste_profile() -> dict[str, Any]:
    """Learn what the user actually downloads from confirmed videos (library).

    Returns weighted title tokens and the channels the user downloaded from, so
    candidates that look like those videos get a ranking bonus.
    """
    try:
        rows = db.query_all(
            "SELECT title, channel, channel_id FROM videos "
            "WHERE status NOT IN ('queued', 'failed') ORDER BY id DESC LIMIT 120"
        )
    except Exception:
        return {"tokens": {}, "channel_ids": set(), "channel_names": set(), "videos": 0}
    counts: Counter[str] = Counter()
    channel_ids: set[str] = set()
    channel_names: set[str] = set()
    for r in rows:
        counts.update(set(_title_tokens(r["title"] or "")))
        cid = (r["channel_id"] or "").strip()
        if cid:
            channel_ids.add(cid)
        name = (r["channel"] or "").strip().lower()
        if name:
            channel_names.add(name)
    tokens = {}
    if counts:
        top = counts.most_common(60)
        peak = top[0][1] or 1
        tokens = {t: round(c / peak, 3) for t, c in top if c >= 2 or len(rows) < 6}
    return {
        "tokens": tokens,
        "channel_ids": channel_ids,
        "channel_names": channel_names,
        "videos": len(rows),
    }


class ScanError(Exception):
    pass


def ytdlp_common_args(settings: dict[str, Any]) -> list[str]:
    d = settings.get("download", {})
    args = ["--ignore-config", "--no-warnings", "--no-color", "--socket-timeout", "25"]
    mode = d.get("cookies_mode")
    if mode == "browser":
        args += ["--cookies-from-browser", str(d.get("cookies_browser") or "chrome")]
    elif mode == "file" and d.get("cookies_file"):
        from pathlib import Path

        args += ["--cookies", str(Path(str(d["cookies_file"])).expanduser())]
    if d.get("proxy"):
        args += ["--proxy", str(d["proxy"])]
    # YouTube now requires a JavaScript runtime to solve signature / n challenges;
    # without it only storyboard images are returned ("Requested format is not available").
    args += ["--js-runtimes", "deno", "--js-runtimes", "node", "--remote-components", "ejs:github"]
    return args


def detect_youtube_auth_error(text: str) -> bool:
    t = (text or "").lower()
    return any(k in t for k in (
        "sign in to confirm you’re not a bot",
        "sign in to confirm you're not a bot",
        "not a bot",
        "sign in to confirm your age",
        "use --cookies-from-browser or --cookies",
    ))


def friendly_ytdlp_error(raw: str) -> str:
    text = raw or ""
    low = text.lower()
    if detect_youtube_auth_error(text):
        return "YouTube 要求登录验证（人机校验）。请到「设置 → 下载与 Cookies」配置登录信息后重试。"
    if "private video" in low:
        return "该视频为私有视频，无法访问。"
    if "members-only" in low or "join this channel" in low:
        return "该视频为频道会员专属内容，当前账号无权下载。"
    if "video unavailable" in low or "this video is unavailable" in low:
        return "视频不可用（可能已删除、设为私享或受地区限制）。"
    if "age-restricted" in low or "confirm your age" in low:
        return "该视频有年龄限制，需要登录 Cookies 后才能访问。"
    if "javascript runtime" in low or "signature solving failed" in low or "only images are available" in low:
        return "YouTube 需要 JavaScript 运行时（Node.js 22+ 或 Deno）与 EJS 挑战求解组件才能解析视频流：请安装 Node.js 或 Deno，并执行 pip install yt-dlp-ejs 后重试。"
    if "requested format is not available" in low:
        return "该视频没有可用的下载格式（若同时提示 JavaScript runtime / signature solving，请安装 Node.js 或 Deno 与 yt-dlp-ejs）。"
    if "no space left on device" in low:
        return "磁盘空间不足，无法完成下载。"
    if "cookies" in low and ("could not" in low or "failed" in low or "unable" in low or "decrypt" in low):
        return "读取 Cookies 失败：请确认浏览器已关闭并允许访问钥匙串，或改用 cookies.txt 文件。"
    if any(k in low for k in ("timed out", "timeout", "connection", "unable to download webpage", "network", "proxy")):
        return "网络连接失败：请检查网络、代理设置，或稍后重试。"
    first = next((ln.strip() for ln in text.splitlines() if "ERROR" in ln or ln.strip()), text.strip())
    return f"YouTube 操作失败：{first[:300]}"


async def _run_cmd(cmd: list[str], timeout: float | None = 90) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=config.ytdlp_env()
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        await stop_process(proc)
        return 124, "", "命令执行超时"
    except BaseException:
        await stop_process(proc)
        raise
    return proc.returncode or 0, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")


def build_queries(topic: dict[str, Any]) -> list[str]:
    kws = [str(k).strip() for k in (topic.get("keywords") or []) if str(k).strip()]
    if not kws:
        kws = [str(topic.get("name") or "").strip()]
    # Keep the strongest query and rotate the remainder within the same API budget.
    kws = list({k.casefold(): k for k in kws}.values())
    if len(kws) > 3:
        offset = int(topic.get("query_cursor") or 0) % (len(kws) - 1)
        kws = [kws[0], *kws[1 + offset:], *kws[1:1 + offset]]
    queries: list[str] = []
    for k in kws[:3]:
        if k not in queries:
            queries.append(k)
    if len(kws) >= 2 and len(queries) < 3:
        combined = f"{kws[0]} {kws[1]}"
        if combined not in queries:
            queries.append(combined)
    return queries[:3] or [str(topic.get("name") or "trending")]


def _best_thumbnail(entry: dict[str, Any]) -> str | None:
    thumbs = entry.get("thumbnails") or []
    best = None
    best_w = -1
    for t in thumbs:
        if not isinstance(t, dict) or not t.get("url"):
            continue
        w = int(t.get("width") or 0)
        if w >= best_w:
            best_w = w
            best = t["url"]
    if best:
        return best
    vid = entry.get("id")
    return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else None


def _freshness(entry: dict[str, Any]) -> tuple[float, str | None]:
    upload_date = entry.get("upload_date")
    days = None
    if upload_date and re.fullmatch(r"\d{8}", str(upload_date)):
        try:
            dt = datetime.strptime(str(upload_date), "%Y%m%d").replace(tzinfo=timezone.utc)
            days = max(0, (datetime.now(timezone.utc) - dt).days)
        except Exception:
            days = None
    if days is None and entry.get("timestamp"):
        try:
            dt = datetime.fromtimestamp(float(entry["timestamp"]), tz=timezone.utc)
            days = max(0, (datetime.now(timezone.utc) - dt).days)
        except Exception:
            days = None
    if days is None:
        return 10.0, None
    if days <= 7:
        return 10.0, f"近 {max(days, 1)} 天发布"
    if days <= 30:
        return 8.5, "近一个月发布"
    if days <= 90:
        return 6.0, "近三个月发布"
    if days <= 365:
        return 3.5, "近一年发布"
    return 1.5, None


def score_entry(
    entry: dict[str, Any],
    topic: dict[str, Any],
    rank: int = 0,
    taste: dict[str, Any] | None = None,
    with_parts: bool = False,
) -> tuple[float, list[str]] | tuple[float, list[str], dict[str, float]]:
    """Score a search result 0–100 and explain why.

    Components: keyword match (≤42), popularity (≤20), freshness (≤10), duration fit (≤15),
    verified channel (+6), search rank bonus (≤7) and — when a ``taste`` profile is given —
    a personalization bonus for candidates that resemble what the user already downloads
    (same channel +10, shared title terms ≤8).
    """
    title = str(entry.get("title") or "")
    channel = str(entry.get("channel") or entry.get("uploader") or "")
    desc = str(entry.get("description") or "")
    keywords = [str(k).lower().strip() for k in (topic.get("keywords") or []) if str(k).strip()]
    title_l = title.lower()
    other_l = f"{channel} {desc}".lower()

    title_hits = [k for k in keywords if k in title_l]
    other_hits = [k for k in keywords if k not in title_hits and k in other_l]
    tokens = {t for k in keywords for t in _title_tokens(k) if len(t) >= 2 and (not t.isascii() or len(t) >= 4)}
    token_hits = [t for t in tokens if t in title_l]

    kw_score = 0.0
    if keywords:
        kw_score = 10.0
        kw_score += min(22.0, 14.0 * len(title_hits))
        kw_score += min(8.0, 4.0 * len(other_hits))
        if not title_hits and token_hits:
            kw_score += min(12.0, 4.0 * len(token_hits))
        kw_score = min(42.0, kw_score)
    else:
        kw_score = 22.0

    views = entry.get("view_count") or 0
    try:
        views = int(views)
    except Exception:
        views = 0
    pop_score = min(20.0, math.log10(max(views, 1)) / 7.0 * 20.0)

    fresh_score, fresh_reason = _freshness(entry)

    dur = entry.get("duration")
    min_d = float(topic.get("min_duration") or 0)
    max_d = float(topic.get("max_duration") or 10**9)
    if dur and min_d <= float(dur) <= max_d:
        dur_score = 15.0
        dur_reason = f"时长 {format_duration(dur)}，符合偏好"
    elif dur:
        dur_score = 6.0
        dur_reason = f"时长 {format_duration(dur)}"
    else:
        dur_score = 8.0
        dur_reason = None

    verified = 6.0 if entry.get("channel_is_verified") else 0.0
    rank_bonus = max(0.0, 7.0 - 0.5 * rank)

    # Personalization: bonus for candidates that look like what the user already downloads.
    taste_score = 0.0
    taste_channel = ""
    taste_tokens: list[str] = []
    if taste:
        cid = str(entry.get("channel_id") or "")
        ch_name = str(entry.get("channel") or entry.get("uploader") or "")
        if (cid and cid in taste.get("channel_ids", ())) or (
            ch_name and ch_name.strip().lower() in taste.get("channel_names", ())
        ):
            taste_score += 10.0
            taste_channel = ch_name or cid
        weights: dict[str, float] = taste.get("tokens") or {}
        if weights:
            present = {t for t in _title_tokens(title) if t in weights}
            if present:
                taste_score += min(8.0, 2.0 * len(present))
                taste_tokens = sorted(present, key=lambda t: -weights[t])[:3]

    total = kw_score + pop_score + fresh_score + dur_score + verified + rank_bonus + taste_score
    score = max(0.0, min(100.0, round(total, 1)))

    reasons: list[str] = []
    if title_hits:
        more = f" 等 {len(title_hits)} 个" if len(title_hits) > 1 else ""
        reasons.append(f"标题命中关键词「{title_hits[0]}」{more}")
    elif token_hits:
        reasons.append("标题涉及相关主题")
    elif keywords:
        reasons.append("来自主题搜索")
    if views:
        reasons.append(f"播放 {format_views(views)}")
    if dur_reason:
        reasons.append(dur_reason)
    if verified:
        reasons.append("认证频道")
    if fresh_reason:
        reasons.append(fresh_reason)
    if taste_channel:
        reasons.append(f"来自你下载过的频道「{taste_channel}」")
    if taste_tokens:
        reasons.append("与你下载过的视频相似：" + "、".join(taste_tokens))
    parts = {
        "keyword": round(kw_score, 1),
        "popularity": round(pop_score, 1),
        "freshness": round(fresh_score, 1),
        "duration": round(dur_score, 1),
        "verified": round(verified, 1),
        "rank": round(rank_bonus, 1),
        "taste": round(taste_score, 1),
    }
    if with_parts:
        return score, reasons, parts
    return score, reasons


def _passes_filters(entry: dict[str, Any], topic: dict[str, Any]) -> bool:
    title = str(entry.get("title") or "")
    channel = str(entry.get("channel") or entry.get("uploader") or "")
    hay = f"{title} {channel}".lower()
    for ex in topic.get("exclude_keywords") or []:
        ex = str(ex).strip().lower()
        if ex and ex in hay:
            return False
    live = str(entry.get("live_status") or "")
    if live in ("is_live", "is_upcoming"):
        return False
    dur = entry.get("duration")
    if dur is not None:
        try:
            d = float(dur)
            if d <= 0 or d < float(topic.get("min_duration") or 0) or d > float(topic.get("max_duration") or 10**9):
                return False
        except Exception:
            pass
    views = entry.get("view_count")
    if views is not None:
        try:
            if int(views) < int(topic.get("min_views") or 0):
                return False
        except Exception:
            pass
    up = entry.get("upload_date")
    window = int(topic.get("upload_within_days") or 0)
    if window > 0 and up and re.fullmatch(r"\d{8}", str(up)):
        try:
            dt = datetime.strptime(str(up), "%Y%m%d").replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - dt).days > window:
                return False
        except Exception:
            pass
    return True


async def _search_query(query: str, topic: dict[str, Any], settings: dict[str, Any]) -> list[dict[str, Any]]:
    prefix = "ytsearchdate" if topic.get("sort_by") == "date" else "ytsearch"
    max_results = int(topic.get("max_results") or 12)
    fetch_n = min(max(max_results * 2, 15), 30)
    if google.connected:
        try:
            return await youtube_api.search(query, fetch_n, "date" if prefix == "ytsearchdate" else "relevance",
                                            int(topic.get("upload_within_days") or 0))
        except GoogleError as exc:
            raise ScanError(str(exc)) from exc
    url = f"{prefix}{fetch_n}:{query}"
    cmd = config.ytdlp_cmd() + ytdlp_common_args(settings) + [
        "--flat-playlist", "--dump-single-json", "--playlist-end", str(fetch_n), url,
    ]
    rc, out, err = await _run_cmd(cmd, timeout=75)
    if rc != 0:
        raise ScanError(friendly_ytdlp_error(err or out))
    try:
        data = json.loads(out)
    except Exception:
        raise ScanError(f"YouTube 搜索返回了无法解析的内容：{(out or err)[:200]}")
    entries = data.get("entries") if isinstance(data, dict) else None
    return [e for e in (entries or []) if isinstance(e, dict)]


async def fetch_video_metadata(url: str, settings: dict[str, Any], timeout: float = 50) -> dict[str, Any]:
    cmd = config.ytdlp_cmd() + ytdlp_common_args(settings) + [
        "-J", "--skip-download", "--no-playlist", url,
    ]
    rc, out, err = await _run_cmd(cmd, timeout=timeout)
    if rc != 0:
        raise ScanError(friendly_ytdlp_error(err or out))
    try:
        data = json.loads(out)
    except Exception:
        raise ScanError("yt-dlp 返回了无法解析的元数据。")
    if not isinstance(data, dict):
        raise ScanError("yt-dlp 未返回视频元数据。")
    return data


def _entry_from_metadata(meta: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    thumbs = meta.get("thumbnails") or []
    thumb = _best_thumbnail({"thumbnails": thumbs, "id": meta.get("id") or existing.get("video_id")})
    return {
        "title": meta.get("title") or existing.get("title"),
        "channel": meta.get("channel") or meta.get("uploader") or existing.get("channel"),
        "channel_id": meta.get("channel_id") or existing.get("channel_id"),
        "duration": meta.get("duration") or existing.get("duration"),
        "view_count": meta.get("view_count") or existing.get("view_count"),
        "thumbnail_url": thumb or existing.get("thumbnail_url"),
        "description": meta.get("description") or "",
        "upload_date": meta.get("upload_date"),
    }


def _apply_enrichment(
    candidate_id: int,
    topic: dict[str, Any],
    meta: dict[str, Any],
    existing: dict[str, Any],
    taste: dict[str, Any] | None = None,
) -> bool:
    """Update candidate from full metadata. Returns False if it violates upload window."""
    fields = _entry_from_metadata(meta, existing)
    window = int(topic.get("upload_within_days") or 0)
    if window > 0 and fields.get("upload_date"):
        try:
            dt = datetime.strptime(str(fields["upload_date"]), "%Y%m%d").replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - dt).days > window:
                db.execute("DELETE FROM candidates WHERE id = ? AND status = 'inbox'", (candidate_id,))
                return False
        except Exception:
            pass
    manual = list((meta.get("subtitles") or {}).keys())
    auto = list((meta.get("automatic_captions") or {}).keys())
    merged = {**existing, **fields}
    score, reasons, parts = score_entry(merged, topic, 0, taste=taste, with_parts=True)
    db.execute(
        """UPDATE candidates SET title=?, channel=?, channel_id=?, duration=?, view_count=?, thumbnail_url=?,
           description=?, upload_date=?, manual_sub_langs=?, auto_sub_langs=?, score=?, reasons=?, score_parts=?, enriched=1
           WHERE id=?""",
        (
            fields["title"], fields["channel"], fields["channel_id"], fields["duration"], fields["view_count"],
            fields["thumbnail_url"], fields["description"], fields["upload_date"],
            json_dumps(manual), json_dumps(auto), score, json_dumps(reasons), json_dumps(parts), candidate_id,
        ),
    )
    return True


async def scan_topic(
    topic_id: int,
    settings: dict[str, Any] | None = None,
    max_new: int | None = None,
    taste: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Search YouTube for one topic, score results and add the best ones as candidates.

    ``max_new`` overrides the topic's own per-scan cap (「每轮新增上限」 in the UI);
    ``taste`` is the personalization profile from :func:`build_taste_profile`.
    """
    settings = settings or get_settings(include_secret=True)
    row = db.query_one("SELECT * FROM topics WHERE id = ?", (topic_id,))
    if not row:
        raise ScanError("主题不存在。")
    topic = db.topic_to_dict(row)
    if (topic.get("kind") or "search") == "subscriptions":
        from . import subscriptions

        try:
            return await subscriptions.sync_subscriptions(settings, max_total=max_new)
        except subscriptions.SubscriptionError as exc:
            raise ScanError(exc.message) from exc
    if taste is None:
        taste = build_taste_profile()
    queries = build_queries(topic)
    errors: list[str] = []

    async def run_one(q: str) -> list[dict[str, Any]]:
        try:
            return await _search_query(q, topic, settings)
        except Exception as exc:
            errors.append(str(exc))
            return []

    results = await asyncio.gather(*(run_one(q) for q in queries))
    if all(len(r) == 0 for r in results) and errors:
        # Every query failed.
        db.execute("UPDATE topics SET last_scan_at=?, updated_at=? WHERE id=?", (now_iso(), now_iso(), topic_id))
        raise ScanError(errors[0])

    merged: dict[str, dict[str, Any]] = {}
    for entries in results:
        for rank, e in enumerate(entries):
            vid = e.get("id")
            if not vid or vid in merged:
                continue
            item = dict(e)
            item["_rank"] = rank
            merged[vid] = item

    filtered = 0
    scored: list[tuple[float, int, dict[str, Any], list[str], dict[str, float]]] = []
    for vid, entry in merged.items():
        if not _passes_filters(entry, topic):
            filtered += 1
            continue
        score, reasons, parts = score_entry(entry, topic, int(entry.get("_rank") or 0), taste=taste, with_parts=True)
        scored.append((score, int(entry.get("_rank") or 0), entry, reasons, parts))
    scored.sort(key=lambda x: (-x[0], x[1]))

    if max_new is None:
        max_new = int(topic.get("max_results") or 12)
    max_new = max(1, min(60, int(max_new)))
    added = 0
    existing_count = 0
    to_enrich: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    ts = now_iso()

    with db.connection() as conn:
        for score, _rank, entry, reasons, parts in scored:
            vid = str(entry["id"])
            existing = conn.execute(
                "SELECT * FROM candidates WHERE topic_id=? AND video_id=?", (topic_id, vid)
            ).fetchone()
            if existing:
                existing_count += 1
                if existing["status"] == "inbox" and not existing["enriched"]:
                    to_enrich.append((existing["id"], entry, db.candidate_to_dict(existing)))
                continue
            if added >= max_new:
                continue
            if conn.execute("SELECT 1 FROM seen_videos WHERE video_id=?", (vid,)).fetchone():
                continue
            title = str(entry.get("title") or "").strip() or vid
            url = entry.get("url") or f"https://www.youtube.com/watch?v={vid}"
            if url.startswith("/watch"):
                url = f"https://www.youtube.com{url}"
            cursor = conn.execute(
                """INSERT OR IGNORE INTO candidates(topic_id, video_id, title, channel, channel_id, duration,
                   view_count, thumbnail_url, url, description, upload_date, score, reasons, score_parts, status, enriched,
                   raw_json, discovered_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    topic_id, vid, title, entry.get("channel") or entry.get("uploader"), entry.get("channel_id"),
                    entry.get("duration"), entry.get("view_count"), _best_thumbnail(entry), url,
                    entry.get("description"), entry.get("upload_date"), score, json_dumps(reasons), json_dumps(parts),
                    "inbox", 0, json_dumps({k: v for k, v in entry.items() if not k.startswith("_")}), ts,
                ),
            )
            if cursor.rowcount:
                added += 1
                if len(to_enrich) < 12:
                    to_enrich.append((cursor.lastrowid, entry, {}))

    # Optional metadata enrichment (uploader subtitle detection, exact upload date).
    enriched = 0
    warning: str | None = None
    enrich_limit = int(settings.get("discovery", {}).get("enrich_top_n", 8))
    if to_enrich and enrich_limit > 0 and not google.connected:
        if not cookies_configured(settings):
            warning = "公开模式下，字幕可用性将在下载时确认。"
        else:
            sem = asyncio.Semaphore(3)
            auth_failed = asyncio.Event()

            async def enrich_one(item: tuple[int, dict[str, Any], dict[str, Any]]) -> None:
                nonlocal enriched
                cid, entry, existing = item
                if auth_failed.is_set():
                    return
                vid = str(entry["id"])
                url = entry.get("url") or f"https://www.youtube.com/watch?v={vid}"
                if url.startswith("/watch"):
                    url = f"https://www.youtube.com{url}"
                try:
                    async with sem:
                        if auth_failed.is_set():
                            return
                        meta = await fetch_video_metadata(url, settings)
                    if _apply_enrichment(cid, topic, meta, existing, taste):
                        enriched += 1
                except ScanError as exc:
                    if detect_youtube_auth_error(str(exc)) or "登录验证" in str(exc):
                        auth_failed.set()
                    # Enrichment is best-effort; never fail the scan.
                except Exception:
                    pass

            await asyncio.gather(*(enrich_one(x) for x in to_enrich[:enrich_limit]))
            if auth_failed.is_set():
                warning = "Cookies 未通过 YouTube 验证，已跳过逐条元数据补全；请检查「设置 → 下载与 Cookies」。"
            if added == 0 and existing_count > 0:
                warning = warning or "本轮没有发现新视频，片单中的已有候选已保留。"

    db.execute("UPDATE topics SET query_cursor=query_cursor+2, last_scan_at=?, updated_at=? WHERE id=?", (now_iso(), now_iso(), topic_id))
    return {
        "topic_id": topic_id,
        "topic_name": topic["name"],
        "queries": queries,
        "scanned": len(merged),
        "filtered": filtered,
        "added": added,
        "existing": existing_count,
        "enriched": enriched,
        "warning": warning,
        "errors": errors[:3],
        "taste_videos": int((taste or {}).get("videos") or 0),
    }


async def youtube_search(query: str, settings: dict[str, Any] | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """Search all of YouTube (yt-dlp ytsearch) and return normalized video cards.

    Used by the 「今日片单」 search box so the user can look beyond the local inbox
    and import any result straight into the pipeline.
    """
    settings = settings or get_settings(include_secret=True)
    query = (query or "").strip()
    if not query:
        raise ScanError("请输入要搜索的关键词。")
    limit = max(1, min(40, int(limit or 20)))
    if google.connected:
        try:
            entries = await youtube_api.search(query, limit)
        except GoogleError as exc:
            raise ScanError(str(exc)) from exc
    else:
        cmd = config.ytdlp_cmd() + ytdlp_common_args(settings) + [
            "--flat-playlist", "--dump-single-json", "--playlist-end", str(limit), f"ytsearch{limit}:{query}",
        ]
        rc, out, err = await _run_cmd(cmd, timeout=75)
        if rc != 0:
            raise ScanError(friendly_ytdlp_error(err or out))
        try:
            data = json.loads(out)
        except Exception:
            raise ScanError("YouTube 搜索返回了无法解析的内容。")
        entries = data.get("entries") if isinstance(data, dict) else None
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        vid = e.get("id")
        if not vid or vid in seen:
            continue
        seen.add(vid)
        items.append({
            "video_id": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": e.get("title") or vid,
            "channel": e.get("channel") or e.get("uploader") or "",
            "channel_id": e.get("channel_id") or "",
            "duration": e.get("duration"),
            "view_count": e.get("view_count"),
            "thumbnail": _best_thumbnail(e),
        })
    return items
