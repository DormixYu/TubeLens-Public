"""Tests for cached Chinese title translation."""
from __future__ import annotations

import asyncio

import pytest

from app import db, settings_store, titles


@pytest.fixture(scope="module", autouse=True)
def _init_db():
    db.init_db()
    yield


def _seed_candidate(video_id: str, title: str) -> None:
    now = "2026-01-01T00:00:00+00:00"
    db.execute(
        "INSERT INTO topics(name, keywords, exclude_keywords, min_duration, max_duration, min_views,"
        " upload_within_days, max_results, sort_by, enabled, auto_scan, scan_interval_minutes, is_sample,"
        " created_at, updated_at) VALUES('T','[]','[]',0,60,0,0,10,'relevance',1,0,360,0,?,?)",
        (now, now),
    )
    tid = db.query_one("SELECT id FROM topics ORDER BY id DESC LIMIT 1")["id"]
    db.execute(
        "INSERT INTO candidates(topic_id, video_id, title, url, discovered_at) VALUES(?,?,?,?,?)",
        (tid, video_id, title, f"https://youtu.be/{video_id}", now),
    )


def test_translate_missing_without_llm_returns_error():
    settings_store.update_settings({"llm": {"base_url": "", "model": "", "api_key": ""}})
    res = asyncio.run(titles.translate_missing("candidates", 5))
    assert res["ok"] is False
    assert res["translated"] == 0


def test_translate_missing_writes_cache(monkeypatch):
    settings_store.update_settings(
        {"llm": {"base_url": "http://127.0.0.1:9/v1", "model": "test-model", "api_key": "k"}}
    )
    _seed_candidate("titlevid001", "Reacting to K-pop")

    async def fake_chat_json(client, messages, **kwargs):
        return {"items": [{"i": 0, "zh": "反应 K-pop"}]}

    monkeypatch.setattr(titles, "chat_json", fake_chat_json)
    res = asyncio.run(titles.translate_missing("candidates", 10))
    assert res["ok"] is True
    assert res["translated"] >= 1
    row = db.query_one("SELECT title_zh FROM candidates WHERE video_id='titlevid001'")
    assert row["title_zh"] == "反应 K-pop"
