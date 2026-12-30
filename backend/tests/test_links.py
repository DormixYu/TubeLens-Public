"""Tests for manual YouTube link parsing, preview and import."""
from __future__ import annotations

import pytest

from app import db, links


@pytest.fixture(scope="module", autouse=True)
def _init_db():
    db.init_db()
    yield


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtube.com/watch?v=dQw4w9WgXcQ&t=42s&list=PL1", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ?si=abc", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/live/dQw4w9WgXcQ?feature=share", "dQw4w9WgXcQ"),
        ("www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/@rescene_official", None),
        ("https://vimeo.com/123456", None),
        ("https://www.youtube.com/watch?v=short", None),
        ("", None),
    ],
)
def test_extract_youtube_id(url, expected):
    assert links.extract_youtube_id(url) == expected


def test_find_youtube_url_inside_clipboard_text():
    text = "看看这个视频 https://youtu.be/dQw4w9WgXcQ?t=3 挺好笑的"
    assert links.find_youtube_url(text) == "https://youtu.be/dQw4w9WgXcQ?t=3"
    assert links.find_youtube_url("https://example.com/watch?v=dQw4w9WgXcQ") is None
    assert links.find_youtube_url("just some text") is None


def test_preview_and_import_link(monkeypatch):
    vid = "abcdEFGHijk"
    meta = {
        "id": vid,
        "title": "Manual import test video",
        "channel": "Test Channel",
        "channel_id": "UC123",
        "duration": 321,
        "view_count": 4567,
        "upload_date": "20261220",
        "description": "hello description",
        "thumbnails": [{"url": "https://i.ytimg.com/vi/abcdEFGHijk/hqdefault.jpg", "width": 480}],
        "subtitles": {"en": [{"ext": "vtt"}]},
        "automatic_captions": {"en": [], "ja": []},
    }

    async def fake_fetch(url, settings, timeout=50):
        assert vid in url
        return meta

    monkeypatch.setattr("app.discovery.fetch_video_metadata", fake_fetch)

    import asyncio

    preview = asyncio.run(links.preview_link(f"https://www.youtube.com/watch?v={vid}"))
    assert preview["video_id"] == vid
    assert preview["title"] == "Manual import test video"
    assert preview["channel"] == "Test Channel"
    assert preview["manual_sub_langs"] == ["en"]
    assert preview["auto_sub_langs"] == ["en", "ja"]
    assert preview["existing"] is None

    result = asyncio.run(links.import_link(f"https://youtu.be/{vid}"))
    assert result["video_id"] == vid
    assert result["created"] is True
    row = db.query_one("SELECT * FROM videos WHERE video_id=?", (vid,))
    assert row and row["title"] == "Manual import test video"
    assert row["topic_name"] == "手动导入"
    assert row["url"] == f"https://www.youtube.com/watch?v={vid}"

    again = asyncio.run(links.import_link(f"https://www.youtube.com/watch?v={vid}"))
    assert again["created"] is False
    assert db.query_one("SELECT COUNT(*) AS n FROM videos WHERE video_id=?", (vid,))["n"] == 1

    with pytest.raises(links.LinkError):
        asyncio.run(links.preview_link("https://example.com/nope"))


def test_playlist_and_batch_limits():
    from pydantic import ValidationError
    from app.schemas import LinkBatchIn

    assert links.is_playlist_url("https://www.youtube.com/playlist?list=PL123")
    assert not links.is_playlist_url("https://example.org/playlist?list=PL123")
    urls = ["https://youtu.be/12345678901"] * 20
    assert LinkBatchIn(urls=urls).urls == urls
    with pytest.raises(ValidationError):
        LinkBatchIn(urls=urls + [urls[0]])
