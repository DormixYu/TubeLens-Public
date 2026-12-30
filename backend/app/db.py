"""SQLite data layer for TubeLens."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator

from . import config
from .utils import json_dumps, json_loads, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    brief TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '[]',
    exclude_keywords TEXT NOT NULL DEFAULT '[]',
    min_duration INTEGER NOT NULL DEFAULT 120,
    max_duration INTEGER NOT NULL DEFAULT 7200,
    min_views INTEGER NOT NULL DEFAULT 0,
    upload_within_days INTEGER NOT NULL DEFAULT 0,
    max_results INTEGER NOT NULL DEFAULT 12,
    sort_by TEXT NOT NULL DEFAULT 'relevance',
    enabled INTEGER NOT NULL DEFAULT 1,
    auto_scan INTEGER NOT NULL DEFAULT 1,
    scan_interval_minutes INTEGER NOT NULL DEFAULT 360,
    last_scan_at TEXT,
    is_sample INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'search',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    video_id TEXT NOT NULL,
    title TEXT NOT NULL,
    channel TEXT,
    channel_id TEXT,
    duration REAL,
    view_count INTEGER,
    thumbnail_url TEXT,
    url TEXT NOT NULL,
    description TEXT,
    upload_date TEXT,
    score REAL NOT NULL DEFAULT 0,
    reasons TEXT NOT NULL DEFAULT '[]',
    score_parts TEXT NOT NULL DEFAULT '{}',
    manual_sub_langs TEXT NOT NULL DEFAULT '[]',
    auto_sub_langs TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'inbox',
    enriched INTEGER NOT NULL DEFAULT 0,
    raw_json TEXT,
    discovered_at TEXT NOT NULL,
    UNIQUE(topic_id, video_id)
);
CREATE INDEX IF NOT EXISTS idx_candidates_status ON candidates(status);
CREATE INDEX IF NOT EXISTS idx_candidates_topic ON candidates(topic_id);

CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT NOT NULL UNIQUE,
    topic_id INTEGER,
    topic_name TEXT,
    title TEXT NOT NULL,
    channel TEXT,
    channel_id TEXT,
    duration REAL,
    view_count INTEGER,
    thumbnail_url TEXT,
    local_thumbnail TEXT,
    description TEXT,
    upload_date TEXT,
    url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    source_video TEXT,
    source_lang TEXT,
    source_subtitle TEXT,
    source_subtitle_kind TEXT,
    subtitle_files TEXT NOT NULL DEFAULT '[]',
    translated_srt TEXT,
    translated_ass TEXT,
    embedded_video TEXT,
    review_json TEXT,
    error TEXT,
    manifest_json TEXT,
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subtitle_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    snapshot BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_versions_owner ON subtitle_versions(owner, id);

CREATE TABLE IF NOT EXISTS video_trash (
    token TEXT PRIMARY KEY,
    video_id TEXT NOT NULL,
    title TEXT NOT NULL,
    deleted_at TEXT NOT NULL,
    state TEXT NOT NULL,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT,
    topic_id INTEGER,
    type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0,
    stage TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    error TEXT,
    detail TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_video ON jobs(video_id, type, id);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS knowledge_bases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    keywords TEXT NOT NULL DEFAULT '[]',
    description TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    is_builtin INTEGER NOT NULL DEFAULT 0,
    model TEXT,
    built_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kb_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kb_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    category TEXT NOT NULL DEFAULT '通用',
    source TEXT NOT NULL,
    target TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    langs TEXT NOT NULL DEFAULT '{}',
    note TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_kb_entries_kb ON kb_entries(kb_id);

CREATE TABLE IF NOT EXISTS seen_videos (
    video_id TEXT PRIMARY KEY,
    title TEXT,
    seen_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS trg_videos_seen AFTER INSERT ON videos
BEGIN
    INSERT OR IGNORE INTO seen_videos(video_id, title, seen_at)
    VALUES (new.video_id, new.title, new.created_at);
END;
CREATE TABLE IF NOT EXISTS subscriptions (
    channel_id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    thumbnail TEXT NOT NULL DEFAULT '',
    subscriber_text TEXT NOT NULL DEFAULT '',
    video_count_text TEXT NOT NULL DEFAULT '',
    last_upload_at TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    synced_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS google_channels (
    channel_id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    thumbnail TEXT NOT NULL DEFAULT '',
    subscriber_text TEXT NOT NULL DEFAULT '',
    video_count_text TEXT NOT NULL DEFAULT '',
    last_upload_at TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    synced_at TEXT NOT NULL
);
"""

SAMPLE_TOPICS: list[dict[str, Any]] = [
    {
        "name": "AI 前沿与智能体",
        "brief": "关注 AI Agent、大模型应用、AI 编程工具与模型能力边界的深度讲解和实测；偏好有观点、有案例的中长视频，不喜欢标题党和短视频切片。",
        "keywords": ["AI agents", "large language models", "AI coding"],
        "exclude_keywords": ["shorts", "reaction", "compilation", "funny"],
        "min_duration": 180,
        "max_duration": 5400,
        "min_views": 5000,
        "max_results": 12,
        "sort_by": "relevance",
        "scan_interval_minutes": 360,
    },
    {
        "name": "科学科普与宇宙",
        "brief": "喜欢物理、宇宙、地球与生命科学方向的深度科普，重视解释清晰、有画面感和叙事感的讲解。",
        "keywords": ["science explainer", "space documentary", "physics explained"],
        "exclude_keywords": ["shorts", "compilation", "top 10"],
        "min_duration": 240,
        "max_duration": 7200,
        "min_views": 20000,
        "max_results": 12,
        "sort_by": "relevance",
        "scan_interval_minutes": 480,
    },
    {
        "name": "独立开发与产品",
        "brief": "关注独立开发者、微型 SaaS、Build in Public、产品设计与增长的真实经验分享，偏好有具体数据和复盘的内容。",
        "keywords": ["indie hacker", "build in public", "micro saas"],
        "exclude_keywords": ["shorts", "giveaway", "course"],
        "min_duration": 120,
        "max_duration": 4800,
        "min_views": 2000,
        "max_results": 12,
        "sort_by": "relevance",
        "scan_interval_minutes": 720,
    },
]


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    # Retry only opening the file. Never replay a transaction.
    for attempt in range(3):
        try:
            conn = sqlite3.connect(str(config.DB_PATH), timeout=30.0)
            break
        except sqlite3.OperationalError as exc:
            if attempt == 2 or "unable to open database file" not in str(exc).lower():
                raise
            time.sleep(0.05 * (attempt + 1))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query_all(sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
    with connection() as conn:
        return conn.execute(sql, params).fetchall()


def query_one(sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
    with connection() as conn:
        return conn.execute(sql, params).fetchone()


def execute(sql: str, params: tuple | list = ()) -> int:
    with connection() as conn:
        cur = conn.execute(sql, params)
        return cur.lastrowid


def execute_rowcount(sql: str, params: tuple | list = ()) -> int:
    with connection() as conn:
        cur = conn.execute(sql, params)
        return cur.rowcount


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after the first release to existing databases."""
    wanted = {
        "kb_entries": [("langs", "TEXT NOT NULL DEFAULT '{}'")],
        "topics": [("query_cursor", "INTEGER NOT NULL DEFAULT 0"), ("kind", "TEXT NOT NULL DEFAULT 'search'")],
        "candidates": [("score_parts", "TEXT NOT NULL DEFAULT '{}'"), ("title_zh", "TEXT")],
        "videos": [("title_zh", "TEXT")],
        "knowledge_bases": [("topic_id", "INTEGER")],
    }
    for table, columns in wanted.items():
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for name, ddl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db() -> None:
    config.ensure_dirs()
    with connection() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        # Backfill: everything already in the library counts as "seen before".
        conn.execute(
            "INSERT OR IGNORE INTO seen_videos(video_id, title, seen_at) "
            "SELECT video_id, title, created_at FROM videos"
        )
    _seed_topics()
    try:
        from .knowledge import seed_builtin_kbs

        seed_builtin_kbs()
    except Exception:
        pass


def _seed_topics() -> None:
    row = query_one("SELECT COUNT(*) AS n FROM topics")
    if row and row["n"] > 0:
        return
    ts = now_iso()
    for t in SAMPLE_TOPICS:
        execute(
            """INSERT INTO topics(name, brief, keywords, exclude_keywords, min_duration, max_duration,
               min_views, upload_within_days, max_results, sort_by, enabled, auto_scan, scan_interval_minutes,
               is_sample, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                t["name"], t["brief"], json_dumps(t["keywords"]), json_dumps(t["exclude_keywords"]),
                t["min_duration"], t["max_duration"], t["min_views"], 0, t["max_results"], t["sort_by"],
                1, 1, t["scan_interval_minutes"], 1, ts, ts,
            ),
        )


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------

def topic_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["keywords"] = json_loads(d.get("keywords"), [])
    d["exclude_keywords"] = json_loads(d.get("exclude_keywords"), [])
    for k in ("enabled", "auto_scan", "is_sample"):
        d[k] = bool(d.get(k))
    return d


def candidate_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for k in ("reasons", "manual_sub_langs", "auto_sub_langs"):
        d[k] = json_loads(d.get(k), [])
    d["score_parts"] = json_loads(d.get("score_parts"), {})
    d["enriched"] = bool(d.get("enriched"))
    d.pop("raw_json", None)
    return d


def video_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["subtitle_files"] = json_loads(d.get("subtitle_files"), [])
    d["manifest"] = json_loads(d.get("manifest_json"), {})
    d.pop("manifest_json", None)
    d["is_demo"] = bool(d.get("is_demo"))
    return d


def job_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["detail"] = json_loads(d.get("detail"), {})
    return d


def is_seen(video_id: str) -> bool:
    """True when the video was ever downloaded / imported, even if it was deleted later."""
    if not video_id:
        return False
    return query_one("SELECT 1 AS n FROM seen_videos WHERE video_id=?", (video_id,)) is not None
