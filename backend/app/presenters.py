"""API presentation helpers: stage derivation, serialization and aggregates."""
from __future__ import annotations

import json
from typing import Any

from . import config, db
from .exporter import list_video_files
from .settings_store import cookies_configured, get_settings, is_llm_configured
from .subtitle import parse_subtitle_file

STAGE_TYPES = ("download", "extract", "translate", "review", "burn")


def _file_exists(video_id: str, rel: str | None) -> bool:
    if not rel:
        return False
    return (config.LIBRARY_DIR / video_id / rel).exists()


def _latest_jobs(video_id: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    rows = db.query_all(
        """SELECT * FROM jobs WHERE video_id=? AND id IN
           (SELECT MAX(id) FROM jobs WHERE video_id=? GROUP BY type)""",
        (video_id, video_id),
    )
    for r in rows:
        out[r["type"]] = db.job_to_dict(r)
    return out


def derive_stages(video: dict[str, Any], latest: dict[str, Any]) -> tuple[dict[str, Any], str, dict[str, Any] | None]:
    vid = video["video_id"]
    lib = config.LIBRARY_DIR / vid
    has_source = _file_exists(vid, video.get("source_video"))
    has_source_sub = _file_exists(vid, video.get("source_subtitle"))
    has_translation = _file_exists(vid, video.get("translated_srt"))
    has_review = bool(video.get("review_json")) or (lib / "translation" / "review.json").exists()
    has_embedded = _file_exists(vid, video.get("embedded_video"))

    done_map = {
        "download": has_source,
        "extract": has_source_sub,
        "translate": has_translation,
        "review": has_review,
        "burn": has_embedded,
    }
    stages: dict[str, Any] = {}
    active_job: dict[str, Any] | None = None
    failed_latest: dict[str, Any] | None = None

    for typ in STAGE_TYPES:
        job = latest.get(typ)
        state = "pending"
        if job and job["status"] in ("queued", "running"):
            state = job["status"]
            if active_job is None or job["id"] > active_job["id"]:
                active_job = job
        elif done_map[typ]:
            state = "done"
            if job and job["status"] == "failed" and (failed_latest is None or job["id"] > failed_latest["id"]):
                failed_latest = job
        elif job and job["status"] == "failed":
            state = "failed"
            if failed_latest is None or job["id"] > failed_latest["id"]:
                failed_latest = job
        elif typ == "translate" and has_source and not has_source_sub:
            state = "blocked"
        stages[typ] = {"state": state, "job": job}

    if active_job:
        phase = "active"
    elif failed_latest:
        # A failed re-run of an already completed stage keeps prior artifacts (attention);
        # otherwise the next pending stage failed and needs action (failed).
        phase = "attention" if done_map.get(failed_latest["type"]) else "failed"
    elif has_embedded:
        phase = "ready"
    elif has_review:
        phase = "reviewed"
    elif has_translation:
        phase = "translated"
    elif has_source:
        phase = "downloaded"
    else:
        phase = "queued"
    return stages, phase, failed_latest


def _review_summary(review: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(review, dict):
        return None
    stats = review.get("stats") or {}
    return {
        "overall_score": review.get("overall_score"),
        "passed": review.get("passed"),
        "scores": review.get("scores"),
        "summary": review.get("summary"),
        "model": review.get("model"),
        "reviewed_at": review.get("reviewed_at"),
        "issues_fixed": stats.get("issues_fixed"),
        "issues_open": stats.get("issues_open"),
        "cues": stats.get("cues"),
    }


def get_review(video: dict[str, Any]) -> dict[str, Any] | None:
    raw = video.get("review_json")
    if raw:
        try:
            return json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            pass
    p = config.LIBRARY_DIR / video["video_id"] / "translation" / "review.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return None


def serialize_video(row: Any, *, latest: dict[str, Any] | None = None, with_files: bool = False, with_jobs: bool = False) -> dict[str, Any]:
    video = db.video_to_dict(row)
    vid = video["video_id"]
    if latest is None:
        latest = _latest_jobs(vid)
    stages, phase, failed_latest = derive_stages(video, latest)
    review = get_review(video)
    video["stages"] = stages
    video["phase"] = phase
    video["active_job"] = next(
        (
            latest[typ]
            for typ in sorted(
                STAGE_TYPES,
                key=lambda t: (latest.get(t) or {}).get("id", -1),
                reverse=True,
            )
            if latest.get(typ) and latest[typ]["status"] in ("queued", "running")
        ),
        None,
    )
    video["last_failed_job"] = failed_latest
    video["latest_jobs"] = latest
    video["review_summary"] = _review_summary(review)
    video["has_source"] = stages["download"]["state"] == "done"
    video["has_source_subtitle"] = bool(video.get("source_subtitle") and _file_exists(vid, video["source_subtitle"]))
    video["extraction"] = (video.get("manifest") or {}).get("extraction") if video.get("source_subtitle_kind") in ("embedded", "ocr", "asr", "fusion") else None
    video["has_translation"] = stages["translate"]["state"] == "done"
    video["has_review"] = stages["review"]["state"] == "done"
    video["has_embedded"] = stages["burn"]["state"] == "done"
    video["thumbnail"] = (
        f"/media/{vid}/{video['local_thumbnail']}" if video.get("local_thumbnail") and _file_exists(vid, video["local_thumbnail"])
        else video.get("thumbnail_url")
    )
    video["stream_url"] = (
        f"/media/{vid}/{video['source_video']}" if video.get("source_video") and _file_exists(vid, video["source_video"]) else None
    )
    video["embedded_url"] = (
        f"/media/{vid}/{video['embedded_video']}" if video.get("embedded_video") and _file_exists(vid, video["embedded_video"]) else None
    )
    video["vtt_url"] = f"/api/videos/{vid}/subtitle.vtt" if video["has_translation"] else None
    if with_files:
        video["files"] = list_video_files(video)
    if with_jobs:
        rows = db.query_all("SELECT * FROM jobs WHERE video_id=? ORDER BY id DESC LIMIT 30", (vid,))
        video["jobs"] = [db.job_to_dict(r) for r in rows]
    return video


def list_videos() -> list[dict[str, Any]]:
    rows = db.query_all("SELECT * FROM videos ORDER BY updated_at DESC, id DESC")
    latest: dict[str, dict[str, Any]] = {}
    for job in db.query_all(
        """SELECT * FROM jobs WHERE id IN
           (SELECT MAX(id) FROM jobs WHERE video_id IS NOT NULL GROUP BY video_id, type)"""
    ):
        latest.setdefault(job["video_id"], {})[job["type"]] = db.job_to_dict(job)
    return [serialize_video(r, latest=latest.get(r["video_id"], {})) for r in rows]


def get_video_detail(video_id: str) -> dict[str, Any] | None:
    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        return None
    detail = serialize_video(row, with_files=True, with_jobs=True)
    detail["review"] = get_review(db.video_to_dict(row))
    meta_path = config.LIBRARY_DIR / video_id / "translation" / "translation_meta.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta.pop("raw_translations", None)
            detail["translation_meta"] = meta
        except Exception:
            detail["translation_meta"] = None
    else:
        detail["translation_meta"] = None
    if detail.get("manifest"):
        detail["manifest"].pop("raw", None)
    return detail


def subtitle_view(video_id: str) -> dict[str, Any] | None:
    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        return None
    video = db.video_to_dict(row)
    lib = config.LIBRARY_DIR / video_id
    source_cues = []
    if video.get("source_subtitle") and (lib / video["source_subtitle"]).exists():
        try:
            source_cues = parse_subtitle_file(lib / video["source_subtitle"], auto=(video.get("source_subtitle_kind") == "auto"))
        except Exception:
            source_cues = []
    zh_cues = []
    if video.get("translated_srt") and (lib / video["translated_srt"]).exists():
        try:
            zh_cues = parse_subtitle_file(lib / video["translated_srt"], auto=False)
        except Exception:
            zh_cues = []
    review = get_review(video) or {}
    issue_map: dict[int, list[dict[str, Any]]] = {}
    for it in review.get("issues") or []:
        cid = it.get("cue_id")
        if cid:
            issue_map.setdefault(int(cid), []).append(it)
    cues: list[dict[str, Any]] = []
    graphics = set(((video.get("manifest") or {}).get("extraction") or {}).get("graphics", [])) if video.get("source_subtitle_kind") == "fusion" else set()
    total = max(len(source_cues), len(zh_cues))
    for i in range(total):
        s = source_cues[i] if i < len(source_cues) else None
        z = zh_cues[i] if i < len(zh_cues) else None
        base = z or s
        cues.append({
            "id": i + 1,
            "start_ms": base.start_ms if base else 0,
            "end_ms": base.end_ms if base else 0,
            "start": base.to_dict()["start"] if base else "",
            "end": base.to_dict()["end"] if base else "",
            "graphic": i + 1 in graphics,
            "source": s.text if s else "",
            "translation": z.text if z else "",
            "issues": issue_map.get(i + 1, []),
        })
    return {
        "video_id": video_id,
        "source": {
            "available": bool(source_cues),
            "language": video.get("source_lang"),
            "kind": video.get("source_subtitle_kind"),
            "file": video.get("source_subtitle"),
            "cues": len(source_cues),
        },
        "translation": {
            "available": bool(zh_cues),
            "file": video.get("translated_srt"),
            "cues": len(zh_cues),
        },
        "review_available": bool(review),
        "cues": cues,
    }


def serialize_candidate(row: Any) -> dict[str, Any]:
    d = db.candidate_to_dict(row)
    d["thumbnail"] = d.get("thumbnail_url") or (
        f"https://i.ytimg.com/vi/{d['video_id']}/hqdefault.jpg" if d.get("video_id") else None
    )
    return d


def list_topics() -> list[dict[str, Any]]:
    rows = db.query_all("SELECT * FROM topics ORDER BY enabled DESC, id ASC")
    inbox_rows = db.query_all("SELECT topic_id, COUNT(*) AS n FROM candidates WHERE status='inbox' GROUP BY topic_id")
    confirmed_rows = db.query_all("SELECT topic_id, COUNT(*) AS n FROM candidates WHERE status='confirmed' GROUP BY topic_id")
    video_rows = db.query_all("SELECT topic_id, COUNT(*) AS n FROM videos GROUP BY topic_id")
    inbox = {r["topic_id"]: r["n"] for r in inbox_rows}
    confirmed = {r["topic_id"]: r["n"] for r in confirmed_rows}
    videos = {r["topic_id"]: r["n"] for r in video_rows}
    kb_rows = db.query_all(
        "SELECT k.topic_id, k.id, k.status, k.name, "
        "(SELECT COUNT(*) FROM kb_entries e WHERE e.kb_id = k.id) AS n "
        "FROM knowledge_bases k WHERE k.topic_id IS NOT NULL"
    )
    kbs = {int(r["topic_id"]): r for r in kb_rows}
    out = []
    for r in rows:
        t = db.topic_to_dict(r)
        t["inbox_count"] = inbox.get(t["id"], 0)
        t["confirmed_count"] = confirmed.get(t["id"], 0)
        t["video_count"] = videos.get(t["id"], 0)
        kb = kbs.get(t["id"])
        t["kb"] = (
            {"id": int(kb["id"]), "name": kb["name"], "status": kb["status"], "entry_count": int(kb["n"])}
            if kb
            else None
        )
        out.append(t)
    return out


def get_stats() -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    counts = db.query_one(
        """SELECT
            (SELECT COUNT(*) FROM candidates WHERE status='inbox') AS inbox,
            (SELECT COUNT(*) FROM videos) AS videos,
            (SELECT COUNT(*) FROM videos WHERE status='ready') AS ready,
            (SELECT COUNT(*) FROM topics) AS topics,
            (SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')) AS active_jobs,
            (SELECT COUNT(*) FROM jobs WHERE status='failed'
                AND datetime(finished_at) >= datetime('now','-1 day')) AS failed_jobs,
            (SELECT COUNT(*) FROM knowledge_bases) AS knowledge_bases,
            (SELECT COUNT(*) FROM kb_entries) AS kb_entries"""
    )
    return {
        **dict(counts),
        "llm_configured": is_llm_configured(settings),
        "cookies_configured": cookies_configured(settings),
    }


def list_jobs(limit: int = 60, active_only: bool = False) -> list[dict[str, Any]]:
    if active_only:
        rows = db.query_all(
            """SELECT j.*, v.title AS video_title, v.thumbnail_url AS video_thumbnail, t.name AS topic_name
               FROM jobs j LEFT JOIN videos v ON v.video_id = j.video_id
               LEFT JOIN topics t ON t.id = j.topic_id
               WHERE j.status IN ('queued','running') ORDER BY j.id DESC LIMIT ?""",
            (limit,),
        )
    else:
        rows = db.query_all(
            """SELECT j.*, v.title AS video_title, v.thumbnail_url AS video_thumbnail, t.name AS topic_name
               FROM jobs j LEFT JOIN videos v ON v.video_id = j.video_id
               LEFT JOIN topics t ON t.id = j.topic_id
               ORDER BY CASE WHEN j.status IN ('queued','running','paused') THEN 0 ELSE 1 END,
                        j.id DESC LIMIT ?""",
            (limit,),
        )
    books = {row["id"]: row["name"] for row in db.query_all("SELECT id,name FROM knowledge_bases")} if any(
        r["type"] == "kb_build" for r in rows
    ) else {}
    out = []
    for r in rows:
        d = db.job_to_dict(r)
        if d["type"] == "kb_build":
            d["kb_name"] = books.get((d.get("detail") or {}).get("kb_id"))
        out.append(d)
    return out
