"""Tests for remembering videos that were downloaded before (even after deletion)."""
from __future__ import annotations

import pytest

from app import db
from app.utils import now_iso


@pytest.fixture(scope="module", autouse=True)
def _init_db():
    db.init_db()
    yield


def test_video_stays_seen_after_deletion():
    ts = now_iso()
    db.execute(
        "INSERT INTO videos(video_id, title, url, status, created_at, updated_at)"
        " VALUES('SEENVID001','曾下载过的视频','https://youtu.be/SEENVID001','queued',?,?)",
        (ts, ts),
    )
    assert db.is_seen("SEENVID001") is True
    db.execute("DELETE FROM videos WHERE video_id='SEENVID001'")
    assert db.is_seen("SEENVID001") is True


def test_unknown_video_is_not_seen():
    assert db.is_seen("NEVERSEEN01") is False


def test_candidates_filter_seen_before_limit_and_total():
    import asyncio

    from app import main

    ts = now_iso()
    db.execute("DELETE FROM candidates WHERE video_id IN ('CANDSEEN01', 'CANDLIVE01')")
    db.execute("DELETE FROM seen_videos WHERE video_id IN ('CANDSEEN01', 'CANDLIVE01')")
    db.execute("DELETE FROM topics WHERE name='候选过滤回归'")
    topic_id = db.execute(
        "INSERT INTO topics(name, keywords, created_at, updated_at) VALUES('候选过滤回归', '[]', ?, ?)",
        (ts, ts),
    )
    for vid, score in (("CANDSEEN01", 100), ("CANDLIVE01", 90)):
        db.execute(
            """INSERT INTO candidates(topic_id, video_id, title, url, status, score, discovered_at)
               VALUES(?, ?, ?, ?, 'inbox', ?, ?)""",
            (topic_id, vid, vid, f"https://youtu.be/{vid}", score, ts),
        )
    db.execute("INSERT INTO seen_videos(video_id, title, seen_at) VALUES('CANDSEEN01', '已看', ?)", (ts,))
    try:
        result = asyncio.run(main.get_candidates(status="inbox", topic_id=topic_id, limit=1))
        assert [item["video_id"] for item in result["items"]] == ["CANDLIVE01"]
        assert result["total"] == 1
    finally:
        db.execute("DELETE FROM candidates WHERE topic_id=?", (topic_id,))
        db.execute("DELETE FROM topics WHERE id=?", (topic_id,))
        db.execute("DELETE FROM seen_videos WHERE video_id IN ('CANDSEEN01', 'CANDLIVE01')")
