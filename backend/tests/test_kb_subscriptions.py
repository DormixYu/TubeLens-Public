"""Tests for KB multi-language/meme building, entry editing, subscriptions and cookie helpers."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from app import cookies, db, discovery, knowledge, subscriptions


@pytest.fixture(scope="module", autouse=True)
def _init_db():
    db.init_db()
    yield


# ---------------------------------------------------------------------------
# Knowledge base: multi-language entries, editing, community research
# ---------------------------------------------------------------------------

def test_clean_entries_keeps_selected_languages_only():
    raw = {
        "entries": [
            {
                "source": "bias", "target": "本命", "aliases": ["최애"],
                "translations": {"en": "bias", "ko": "최애", "ja": "推し", "fr": "bias préféré", "ko ": "최애"},
                "note": "最喜欢的成员",
            },
            {"source": "", "target": "x"},
            "garbage",
        ]
    }
    out = knowledge._clean_entries(raw, "术语", ["en", "ko", "ja"])
    assert len(out) == 1
    e = out[0]
    assert e["source"] == "bias" and e["target"] == "本命"
    # "en" equals source -> dropped; ko/ja kept; fr not requested -> dropped
    assert e["langs"] == {"ko": "최애", "ja": "推し"}
    assert e["category"] == "术语"


def test_entry_messages_include_language_instructions():
    kb = {"name": "K-pop", "keywords": ["Kpop"]}
    cat = {"name": "术语", "focus": "饭圈黑话"}
    text = "\n".join(m["content"] for m in knowledge._entries_messages(kb, cat, ["en", "ko", "ja"]))
    assert "英语（en）" in text and "韩语（ko）" in text and "日语（ja）" in text
    assert "translations" in text
    # no language instruction when none selected
    plain = "\n".join(m["content"] for m in knowledge._entries_messages(kb, cat, []))
    assert "translations" not in plain


def test_meme_messages_use_community_text():
    kb = {"name": "K-pop", "keywords": ["Kpop"]}
    msgs = knowledge._meme_messages(kb, "[Reddit r/kpop · 120 赞] delulu is the solulu", ["ko"])
    text = "\n".join(m["content"] for m in msgs)
    assert "delulu is the solulu" in text
    assert "梗与圈内用语" in text
    assert "韩语（ko）" in text


def test_community_digest_parses_reddit_and_hn(monkeypatch):
    def fake_get(url, *, params=None, headers=None, proxy=None, timeout=15.0, ua=""):
        if "reddit" in url:
            return 200, json.dumps({"data": {"children": [
                {"data": {"title": "What does delulu mean?", "selftext": "I keep seeing it everywhere", "subreddit": "kpop", "score": 120}},
            ]}})
        return 200, json.dumps({"hits": [{"title": "Ask HN: Kpop fandom slang", "points": 42}]})

    monkeypatch.setattr(subscriptions, "http_get", fake_get)
    digest = asyncio.run(knowledge._fetch_community_digest({"name": "K-pop", "keywords": ["Kpop"]}))
    assert digest["posts"] == 2
    assert "Reddit r/kpop" in digest["text"] and "delulu" in digest["text"]
    assert "Hacker News" in digest["text"]
    assert set(digest["sources"]) == {"reddit", "hackernews"}


def test_community_digest_survives_network_failure(monkeypatch):
    def boom(*a, **k):
        raise OSError("network down")

    monkeypatch.setattr(subscriptions, "http_get", boom)
    digest = asyncio.run(knowledge._fetch_community_digest({"name": "K-pop", "keywords": ["Kpop"]}))
    assert digest["posts"] == 0 and digest["text"] == ""
    assert any(e.startswith("reddit:") for e in digest["errors"])


def test_add_update_entry_with_langs_and_matching():
    kb = knowledge.create_kb("测试多语言库", ["测试词"], "")
    e = knowledge.add_entry(kb["id"], source="comeback", target="回归", category="术语", aliases=["컴백"], langs={"ko": "컴백", "ja": "カムバック"})
    assert e["langs"] == {"ko": "컴백", "ja": "カムバック"}
    # Matching should hit through a language form, not only source/aliases
    hits = knowledge.match_entries("이번 カムバック 기대돼", title="", description="")
    assert any(h["id"] == e["id"] for h in hits)

    upd = knowledge.update_entry(
        kb["id"], e["id"], source="comeback", target="回归期", category="术语",
        aliases=["컴백"], note="改过的说明", langs={"ja": "カムバック"},
    )
    assert upd["target"] == "回归期" and upd["note"] == "改过的说明"
    assert upd["langs"] == {"ja": "カムバック"} and upd["origin"] == "manual"
    with pytest.raises(knowledge.KnowledgeError):
        knowledge.update_entry(kb["id"], 999999, source="x", target="y")
    with pytest.raises(knowledge.KnowledgeError):
        knowledge.update_entry(kb["id"], e["id"], source="", target="y")


def test_kb_prompt_block_shows_language_forms():
    block = knowledge.kb_prompt_block([
        {"source": "bias", "target": "本命", "aliases": ["최애"], "langs": {"ko": "최애", "ja": "推し"}, "note": "最喜欢的成员"},
    ])
    assert "- bias → 本命" in block
    assert "韩语：최애" in block and "日语：推し" in block
    assert "别名：최애" in block


# ---------------------------------------------------------------------------
# Subscriptions: channel feed parsing, RSS parsing, sync into candidates
# ---------------------------------------------------------------------------

def _feed_html(channels):
    data = {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {"content": {"sectionListRenderer": {"contents": [
        {"shelfRenderer": {"content": {"gridRenderer": {"items": [
            {"gridChannelRenderer": {
                "channelId": cid,
                "title": {"simpleText": title},
                "thumbnail": {"thumbnails": [{"url": "https://yt3.example/s.jpg", "width": 88}]},
                "subscriberCountText": {"simpleText": "1.2M subscribers"},
                "videoCountText": {"simpleText": "340 videos"},
            }} for cid, title in channels
        ]}}}},
    ]}}}}]}}}
    return f"<html><script>var ytInitialData = {json.dumps(data)};</script></html>"


def test_parse_channels_from_feed():
    html = _feed_html([("UCaaaaaaaaaaaaaaaaaaaaaa", "Channel A"), ("UCbbbbbbbbbbbbbbbbbbbbbb", "Channel B")])
    chans = subscriptions.parse_channels_from_feed(html)
    assert [c["channel_id"] for c in chans] == ["UCaaaaaaaaaaaaaaaaaaaaaa", "UCbbbbbbbbbbbbbbbbbbbbbb"]
    assert chans[0]["title"] == "Channel A" and chans[0]["subscriber_text"] == "1.2M subscribers"
    assert chans[0]["thumbnail"] == "https://yt3.example/s.jpg"
    assert subscriptions.parse_channels_from_feed("<html>no data</html>") == []


RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
  <author><name>Test Channel</name></author>
  <entry>
    <id>yt:video:VID1</id><yt:videoId>VID1</yt:videoId><title>Fresh upload</title>
    <published>2026-12-28T01:00:00+00:00</published>
    <media:group><media:thumbnail url="https://i.ytimg.com/vi/VID1/hq.jpg"/><media:community><media:statistics views="1234"/></media:community></media:group>
  </entry>
  <entry>
    <id>yt:video:VID2</id><yt:videoId>VID2</yt:videoId><title>Older upload</title>
    <published>2026-11-01T01:00:00+00:00</published>
    <media:group><media:community><media:statistics views="99"/></media:community></media:group>
  </entry>
</feed>"""


def test_parse_rss_uploads():
    vids = subscriptions.parse_rss_uploads(RSS_XML, "UCabc")
    assert len(vids) == 2
    assert vids[0]["video_id"] == "VID1" and vids[0]["title"] == "Fresh upload"
    assert vids[0]["view_count"] == 1234 and vids[0]["channel"] == "Test Channel"
    assert vids[0]["upload_date"] == "20261228"
    assert vids[1]["thumbnail"] == "https://i.ytimg.com/vi/VID2/hqdefault.jpg"
    assert subscriptions.parse_rss_uploads("not xml", "x") == []


def test_has_login():
    assert subscriptions._has_login("SID=abc; PREF=1")
    assert subscriptions._has_login("__Secure-1PSID=xyz")
    assert not subscriptions._has_login("PREF=1; VISITOR_INFO1_LIVE=2")


def test_sync_subscriptions_adds_candidates(monkeypatch):
    from app.utils import now_iso

    ts = now_iso()
    db.execute("DELETE FROM candidates WHERE video_id IN ('VID1','VID2')")
    db.execute("DELETE FROM subscriptions WHERE channel_id='UCabc'")
    db.execute(
        "INSERT INTO subscriptions(channel_id, title, thumbnail, subscriber_text, video_count_text, enabled, synced_at) VALUES(?,?,?,?,?,?,?)",
        ("UCabc", "Test Channel", "", "1K", "", 1, ts),
    )

    def fake_get(url, *, params=None, headers=None, proxy=None, timeout=15.0, ua=""):
        assert "feeds/videos.xml" in url and params["channel_id"] == "UCabc"
        return 200, RSS_XML

    monkeypatch.setattr(subscriptions, "http_get", fake_get)
    res = asyncio.run(subscriptions.sync_subscriptions({"download": {}}, within_days=7, max_total=10))
    assert res["kind"] == "subscriptions" and res["channels"] == 1
    assert res["added"] >= 1
    topic = subscriptions.ensure_subscription_topic()
    assert topic["kind"] == "subscriptions"
    rows = db.query_all("SELECT * FROM candidates WHERE topic_id=? AND video_id='VID1'", (topic["id"],))
    assert len(rows) == 1
    row = rows[0]
    assert row["status"] == "inbox" and "关注的频道" in row["reasons"]
    assert "Test Channel" in row["reasons"]
    # VID2 is older than 7 days -> filtered out
    assert not db.query_one("SELECT id FROM candidates WHERE topic_id=? AND video_id='VID2'", (topic["id"],))
    # second sync is idempotent
    res2 = asyncio.run(subscriptions.sync_subscriptions({"download": {}}, within_days=7, max_total=10))
    assert res2["added"] == 0 and res2["existing"] >= 1
    db.execute("DELETE FROM candidates WHERE video_id='VID1'")
    db.execute("DELETE FROM subscriptions WHERE channel_id='UCabc'")


def test_discovery_routes_subscription_topics_to_subscription_sync(monkeypatch):
    topic = subscriptions.ensure_subscription_topic()
    called = []

    async def fake_sync(settings, *, max_total=None):
        called.append((settings, max_total))
        return {"kind": "subscriptions", "added": 0}

    monkeypatch.setattr(subscriptions, "sync_subscriptions", fake_sync)
    settings = {"download": {}}
    result = asyncio.run(discovery.scan_topic(topic["id"], settings, max_new=3))
    assert result["kind"] == "subscriptions"
    assert called == [(settings, 3)]


# ---------------------------------------------------------------------------
# Cookies helpers
# ---------------------------------------------------------------------------

def test_cookie_header_from_file_filters_domains_and_expiry():
    import shutil
    import tempfile
    from pathlib import Path

    d = Path(tempfile.mkdtemp(prefix="tubelens_cookie_"))
    try:
        p = d / "cookies.txt"
        future = int(time.time()) + 3600
        past = int(time.time()) - 3600
        p.write_text(
            "# Netscape HTTP Cookie File\n"
            f".youtube.com\tTRUE\t/\tTRUE\t{future}\tSID\tabc\n"
            f"#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t{future}\tLOGIN_INFO\tli\n"
            f".google.com\tTRUE\t/\tTRUE\t0\tPREF\tf1=1\n"
            f".google.com\tTRUE\t/\tTRUE\t0\tSID\tgoogle-sid\n"
            f".youtube.com\tTRUE\t/\tTRUE\t{past}\tOLD\tgone\n"
            f".example.com\tTRUE\t/\tFALSE\t0\tOTHER\tnope\n",
            encoding="utf-8",
        )
        header = cookies._cookie_header_from_file(p)
        assert "SID=abc" in header and "PREF=f1=1" in header and "LOGIN_INFO=li" in header
        # duplicate names resolve to the youtube.com value
        assert "SID=google-sid" not in header
        assert "OLD=gone" not in header and "OTHER=nope" not in header
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_youtube_cookie_header_requires_configuration():
    with pytest.raises(cookies.CookieError):
        cookies.youtube_cookie_header({"download": {"cookies_mode": "none"}})


# ---------------------------------------------------------------------------
# Global YouTube search
# ---------------------------------------------------------------------------

def test_youtube_search_normalizes_flat_results(monkeypatch):
    payload = {"entries": [
        {"id": "aaaaaaaaaaa", "title": "Result A", "channel": "Chan A", "channel_id": "UC1", "duration": 120, "view_count": 1000, "thumbnails": [{"url": "https://t/s.jpg", "width": 320}]},
        {"id": "aaaaaaaaaaa", "title": "duplicate"},
        {"id": "bbbbbbbbbbb", "title": "Result B", "uploader": "Chan B", "url": "/watch?v=bbbbbbbbbbb"},
        "junk",
    ]}

    async def fake_run(cmd, timeout=90):
        assert any("ytsearch5:" in c for c in cmd)
        return 0, json.dumps(payload), ""

    monkeypatch.setattr(discovery, "_run_cmd", fake_run)
    items = asyncio.run(discovery.youtube_search("test query", {"download": {}}, limit=5))
    assert [i["video_id"] for i in items] == ["aaaaaaaaaaa", "bbbbbbbbbbb"]
    assert items[0]["url"] == "https://www.youtube.com/watch?v=aaaaaaaaaaa"
    assert items[0]["thumbnail"] == "https://t/s.jpg"
    assert items[1]["channel"] == "Chan B"
    with pytest.raises(discovery.ScanError):
        asyncio.run(discovery.youtube_search("   ", {"download": {}}))


def test_existing_subscription_upload_does_not_consume_new_limit(monkeypatch):
    monkeypatch.setattr(subscriptions, "list_subscriptions", lambda: [
        {"channel_id": "test", "enabled": True, "title": "test"}
    ])
    monkeypatch.setattr(subscriptions, "http_get", lambda *a, **kw: (200, ""))
    monkeypatch.setattr(subscriptions, "parse_rss_uploads", lambda *a: [
        {"video_id": "cap-first"}, {"video_id": "cap-second"}
    ])
    try:
        for _ in range(2):
            result = asyncio.run(subscriptions.sync_subscriptions({"download": {}}, max_total=1))
            assert result["added"] == 1
        assert result["existing"] == 1
    finally:
        db.execute("DELETE FROM candidates WHERE video_id IN ('cap-first','cap-second')")
