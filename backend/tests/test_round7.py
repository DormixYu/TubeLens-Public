"""Round 7: personalization scoring, per-scan cap, native subtitle sizing, custom fonts, KB refresh."""
from __future__ import annotations

import asyncio

import pytest

from app import config, db, discovery, knowledge
from app.subtitle import Cue, cues_to_ass


@pytest.fixture(scope="module", autouse=True)
def _init_db():
    db.init_db()
    yield


def _topic(**over):
    t = {
        "name": "AI 前沿",
        "keywords": ["AI agents"],
        "exclude_keywords": [],
        "min_duration": 120,
        "max_duration": 3600,
        "min_views": 0,
        "upload_within_days": 0,
        "max_results": 12,
        "sort_by": "relevance",
    }
    t.update(over)
    return t


# ---------------------------------------------------------------------------
# Scoring: explanation parts + personalization
# ---------------------------------------------------------------------------

def test_score_entry_parts_sum_to_total():
    entry = {"title": "AI agents explained", "channel": "Lab", "view_count": 100000, "duration": 600, "channel_is_verified": True}
    score, reasons, parts = discovery.score_entry(entry, _topic(), 0, with_parts=True)
    assert set(parts) == {"keyword", "popularity", "freshness", "duration", "verified", "rank", "taste"}
    assert abs(sum(parts.values()) - score) < 0.6  # total is clamped to 0..100
    assert parts["keyword"] >= 24 and parts["taste"] == 0


def test_score_entry_taste_bonus_for_channel_and_terms():
    taste = {"tokens": {"rescene": 1.0, "reaction": 0.6}, "channel_ids": {"UC1"}, "channel_names": {"my reacts k-pop"}, "videos": 5}
    plain = {"title": "RESCENE reaction mashup", "channel": "Other", "channel_id": "UC9", "view_count": 1000, "duration": 600}
    same_channel = dict(plain, channel="MY reacts K-POP", channel_id="UC1")
    s0, r0, p0 = discovery.score_entry(plain, _topic(keywords=[]), 3, taste=taste, with_parts=True)
    s1, r1, p1 = discovery.score_entry(same_channel, _topic(keywords=[]), 3, taste=taste, with_parts=True)
    assert p0["taste"] == 4.0  # two shared title terms -> 2 x 2.0
    assert p1["taste"] == 14.0  # channel (+10) plus the two terms (+4)
    assert s1 > s0
    assert any("与你下载过的视频相似" in r for r in r0)
    assert any("来自你下载过的频道" in r for r in r1)
    # default signature stays a 2-tuple for existing callers
    assert len(discovery.score_entry(plain, _topic(), 0)) == 2


def test_build_taste_profile_learns_from_library():
    db.execute("DELETE FROM videos WHERE video_id IN ('ta1','ta2','ta3')")
    ts = "2026-12-28T00:00:00+00:00"
    for vid, title, ch in (("ta1", "RESCENE reaction to LOVE ATTACK", "MY reacts"), ("ta2", "RESCENE encore reaction", "MY reacts")):
        db.execute(
            """INSERT INTO videos(video_id, title, channel, channel_id, url, status, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (vid, title, ch, "UCX", f"https://www.youtube.com/watch?v={vid}", "ready", ts, ts),
        )
    db.execute(
        """INSERT INTO videos(video_id, title, channel, channel_id, url, status, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        ("ta3", "failedtaskmustnotlearn", "Failed Channel", "UCFAIL", "https://www.youtube.com/watch?v=ta3", "failed", ts, ts),
    )
    profile = discovery.build_taste_profile()
    assert profile["videos"] >= 2
    assert "rescene" in profile["tokens"] and "reaction" in profile["tokens"]
    assert "UCX" in profile["channel_ids"] and "my reacts" in profile["channel_names"]
    assert "failedtaskmustnotlearn" not in profile["tokens"]
    assert "UCFAIL" not in profile["channel_ids"]
    db.execute("DELETE FROM videos WHERE video_id IN ('ta1','ta2','ta3')")


# ---------------------------------------------------------------------------
# Subtitles: native-resolution sizing + custom font
# ---------------------------------------------------------------------------

def _cues():
    return [Cue(index=1, start_ms=0, end_ms=2000, text="中文字幕测试")]


def test_ass_scales_font_with_resolution():
    hd = cues_to_ass(_cues(), font_size=52, video_width=1920, video_height=1080)
    uhd = cues_to_ass(_cues(), font_size=52, video_width=3840, video_height=2160)
    sd = cues_to_ass(_cues(), font_size=52, video_width=1280, video_height=720)
    assert "PlayResX: 1920" in hd and "Style: Default,PingFang SC,52," in hd
    assert "PlayResX: 3840" in uhd and "PlayResY: 2160" in uhd and "Style: Default,PingFang SC,104," in uhd
    assert "PlayResY: 720" in sd and "Style: Default,PingFang SC,35," in sd
    # tiny baseline on a low-resolution video is floored so it stays readable
    tiny = cues_to_ass(_cues(), font_size=28, video_width=1280, video_height=720)
    assert "Style: Default,PingFang SC,30," in tiny
    # native=False keeps the legacy 1080p canvas
    legacy = cues_to_ass(_cues(), font_size=52, video_width=3840, video_height=2160, native=False)
    assert "PlayResX: 1920" in legacy and "Style: Default,PingFang SC,52," in legacy


def test_resolve_font_honours_custom_family_and_file():
    _, auto_family = config.resolve_font({})
    assert auto_family
    _, fam = config.resolve_font({"subtitle": {"font_family": "Songti SC"}})
    assert fam == "Songti SC"
    if config.BUNDLED_FONT.exists():
        path, fam2 = config.resolve_font({"subtitle": {"font_file": str(config.BUNDLED_FONT)}})
        assert path == config.BUNDLED_FONT
        assert fam2 and fam2 != str(config.BUNDLED_FONT)
        fonts = config.burn_fonts_for({"subtitle": {"font_file": str(config.BUNDLED_FONT)}})
        assert config.BUNDLED_FONT in fonts
    assert "PingFang SC" in config.FONT_CHOICES


# ---------------------------------------------------------------------------
# Knowledge base: incremental refresh keeps existing entries
# ---------------------------------------------------------------------------

def test_build_kb_refresh_only_appends(monkeypatch):
    kb = knowledge.create_kb("增量测试库", ["测试词"], "")
    knowledge.add_entry(kb["id"], source="bias", target="本命", category="术语", aliases=["최애"], langs={"ko": "최애"})

    async def fake_chat_json(client, messages, *, validator=None, **kwargs):
        text = "\n".join(m["content"] for m in messages)
        if "categories" in text and "summary" in text:
            data = {"summary": "测试概要", "categories": [{"name": "术语", "focus": "黑话"}]}
        else:
            data = {"entries": [
                {"source": "bias", "target": "本命", "aliases": [], "note": "旧条目重复"},
                {"source": "maknae", "target": "忙内", "aliases": [], "translations": {"ko": "막내"}, "note": "新条目"},
            ]}
        return validator(data) if validator else data

    async def fake_digest(kb_, proxy=None, max_posts=36):
        return {"text": "", "posts": 0, "sources": [], "errors": []}

    monkeypatch.setattr(knowledge, "chat_json", fake_chat_json)
    monkeypatch.setattr(knowledge, "_fetch_community_digest", fake_digest)

    class FakeClient:
        model = "test-model"

    res = asyncio.run(knowledge.build_kb(FakeClient(), kb["id"], langs=["ko"], refresh=True))
    assert res["refresh"] is True and res["added"] == 1 and res["entries"] == 2
    detail = knowledge.get_kb(kb["id"])
    sources = [e["source"] for e in detail["entries"]]
    assert sources.count("bias") == 1 and "maknae" in sources
    # the manual entry kept its origin and was not overwritten
    bias = next(e for e in detail["entries"] if e["source"] == "bias")
    assert bias["origin"] == "manual"
    maknae = next(e for e in detail["entries"] if e["source"] == "maknae")
    assert maknae["langs"] == {"ko": "막내"} and maknae["origin"] == "llm"
    knowledge.delete_kb(kb["id"])
