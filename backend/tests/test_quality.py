"""Checks with synthetic text, media and mocked providers only."""
import subprocess
from types import SimpleNamespace

import pytest

from app import asr, config, cookies, db, discovery, knowledge, main, quality, settings_store
from app.schemas import TopicParseIn
from app.subtitle import Cue, check_programmatic


@pytest.fixture(autouse=True, scope="module")
def initialize():
    db.init_db()


def test_cookie_failure_keeps_file_and_filters_unrelated_sites():
    valid = ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tdemo"
    try:
        cookies.save_pasted("\ufeff" + valid + "\n.example.org\tTRUE\t/\tTRUE\t0\tPREF\tother")
        saved = config.cookies_file_path().read_text()
        assert ".example.org" not in saved
        for bad in [valid.replace("0", "123"), valid.replace(".youtube.com", ".notyoutube.com"),
                    valid.replace("SID", "PREF"), valid.replace("0", "invalid")]:
            with pytest.raises(cookies.CookieError):
                cookies.save_pasted(bad)
            assert config.cookies_file_path().read_text() == saved
    finally:
        cookies.clear_cookies()


def test_browser_failure_does_not_change_browser(monkeypatch):
    called = []

    def fail(name):
        called.append(name)
        raise cookies.CookieError("unavailable")

    monkeypatch.setattr(cookies, "_export_from_single_browser", fail)
    with pytest.raises(cookies.CookieError):
        cookies.export_from_browser("chrome")
    assert called == ["chrome"]


def test_rotating_queries_include_tail():
    topic = {"keywords": ["primary", "a", "A", "b", "c", "d", "e"]}
    scans = [discovery.build_queries({**topic, "query_cursor": i}) for i in (0, 2, 4)]
    assert all(len(batch) == 3 and batch[0] == "primary" for batch in scans)
    assert {q.lower() for batch in scans for q in batch} == {"primary", "a", "b", "c", "d", "e"}


@pytest.mark.asyncio
async def test_confirmed_exclusions_survive_model(monkeypatch):
    async def fake(*args, **kwargs):
        return {"keywords": ["Studio Interview", "studio  interview", "studio shorts"]}

    monkeypatch.setattr(main, "chat_json", fake)
    monkeypatch.setattr(main, "is_llm_configured", lambda settings: True)
    monkeypatch.setattr(main.LLMClient, "from_settings", lambda settings: None)
    r = await main.parse_topic(TopicParseIn(text="interview", confirmed={"excludes": ["Shorts"]}))
    assert r["topic"]["exclude_keywords"] == ["Shorts"]
    assert r["topic"]["keywords"] == ["Studio Interview"]


@pytest.mark.asyncio
async def test_full_rebuild_preserves_user_alias_and_topic_scope(monkeypatch):
    async def digest(*args, **kwargs):
        return {"text": "", "sources": [], "posts": 0}

    async def generate(client, messages, validator=None, **kwargs):
        if not validator:
            return {"categories": [{"name": "人物"}]}
        return validator({"entries": [{"source": "TestAlias", "target": "忽略"},
                                      {"source": "OtherExample", "target": "新增"}]})

    monkeypatch.setattr(knowledge, "_fetch_community_digest", digest)
    monkeypatch.setattr(knowledge, "chat_json", generate)
    kb = knowledge.create_kb("专题用词", ["访谈"], topic_id=96969)
    try:
        knowledge.add_entry(kb["id"], source="RealExample", target="人工译名", aliases=["TestAlias"])
        r = await knowledge.build_kb(SimpleNamespace(model="fake"), kb["id"], refresh=False)
        assert r["entries"] == 2 and r["added"] == 1 and r["categories"] == 1
        assert knowledge.match_entries("TestAlias", topic_id=96969)[0]["target"] == "人工译名"
        assert not knowledge.match_entries("TestAlias", topic_id=78787)
        assert "TestAlias" in knowledge.recognition_terms({"topic_id": 96969}, {})
    finally:
        knowledge.delete_kb(kb["id"])


def test_screen_text_and_dialogue_can_overlap():
    screen = Cue(1, 100, 1900, "紧张中")
    speech = Cue(1, 100, 1700, "我没看见")
    lines, graphics = quality.layers([screen], [speech])
    assert len(lines) == 2 and graphics == [2]
    assert quality.layers([speech], [speech]) == ([speech], [])
    _, stats = check_programmatic(lines, lines, {"graphics": graphics}, source_kind="fusion")
    assert stats["overlaps"] == 0
    _, stats = check_programmatic(lines, lines, {})
    assert stats["overlaps"] == 1


def test_audio_check_samples_real_ffmpeg_and_maps_offsets(tmp_path, monkeypatch):
    if not config.get_ffprobe_bin():
        pytest.skip("ffprobe unavailable")
    path = tmp_path / "silence.wav"
    subprocess.run([config.get_ffmpeg_bin(), "-loglevel", "error", "-f", "lavfi", "-i",
                    "anullsrc=r=16000:cl=mono", "-t", "100", str(path)], check=True)

    def recognize(path, settings, duration, *, samples):
        assert len(samples) == 54 * 16000
        return {"language": "en", "cues": [
            {"start_ms": start, "end_ms": start + 1000, "text": "hello world"}
            for start in (6000, 23000, 42000)
        ]}

    monkeypatch.setattr(asr, "_transcribe_local", recognize)
    source = [Cue(i, t, t + 1000, "hello world") for i, t in enumerate([10000, 50000, 90000], 1)]
    result = quality.sample({}, path, source, {"translation": {"kb_enabled": False}})
    assert result["windows"] == 3 and result["lines"] == 3
    assert [item["id"] for item in result["findings"]] == [2]
    assert result["findings"][0]["start_ms"] == 49000
    assert not settings_store.DEFAULT_SETTINGS["extract"]["audio_check"]
