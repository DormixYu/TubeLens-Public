import base64
import hashlib
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app import config, db, discovery, extractor, google_auth as auth, knowledge, youtube_api


@pytest.fixture
def account(monkeypatch, tmp_path):
    db.init_db()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(auth, "sys", SimpleNamespace(platform="darwin"))
    store = {}
    fake = SimpleNamespace(set_password=lambda s, k, v: store.update({k: v}),
                           get_password=lambda s, k: store[k], delete_password=lambda s, k: store.pop(k))
    monkeypatch.setattr(auth, "_keychain", lambda: fake)
    return store


@pytest.mark.asyncio
async def test_browser_login_and_refresh(account, monkeypatch):
    google = auth.GoogleAuth()
    with pytest.raises(auth.GoogleError):
        await google.start({"web": {}})
    url = await google.start({"installed": {"client_id": "abc.apps.googleusercontent.com", "client_secret": "private"}})
    q = parse_qs(urlsplit(url).query)
    assert q["scope"] == [auth.SCOPE] and "private" not in url
    redirect = q["redirect_uri"][0]
    assert redirect.startswith("http://127.0.0.1:")

    def respond(req):
        assert "cookie" not in req.headers
        form = parse_qs(req.content.decode())
        if req.url.path == "/token":
            if form["grant_type"] == ["authorization_code"]:
                digest = hashlib.sha256(form["code_verifier"][0].encode()).digest()
                assert base64.urlsafe_b64encode(digest).decode().rstrip("=") == q["code_challenge"][0]
                return httpx.Response(200, json={"scope": auth.SCOPE, "refresh_token": "offline", "access_token": "short"})
            assert form["refresh_token"] == ["offline"]
            return httpx.Response(200, json={"access_token": "renewed"})
        if req.url.path == "/revoke":
            assert form == {"token": ["offline"]}
            return httpx.Response(200)
        assert req.headers["Authorization"] == "Bearer renewed"
        return httpx.Response(200, json={"items": []})

    monkeypatch.setattr(auth, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    async with httpx.AsyncClient(trust_env=False) as browser:
        assert (await browser.get(redirect, params={"state": "invalid"})).status_code == 400
        assert google.pending
        res = await browser.get(redirect, params={"state": q["state"][0], "code": "code"})
        assert res.status_code == 200
    assert google.marker.read_text() in account and "short" not in str(account)
    assert "private" not in str(google.status())
    restarted = auth.GoogleAuth()
    assert await restarted.api("subscriptions") == {"items": []}
    assert await restarted.disconnect() == ""
    assert not restarted.connected and not account


@pytest.mark.asyncio
async def test_missing_scope(account, monkeypatch):
    async def response(*args, **kwargs):
        return {"scope": "email", "refresh_token": "offline", "access_token": "short"}

    monkeypatch.setattr(auth, "_request", response)
    google = auth.GoogleAuth()
    with pytest.raises(auth.GoogleError, match="只读"):
        await google._exchange(dict(client_id="id", client_secret="", code_verifier="test", redirect_uri="test"), "code")
    assert not account and not google.connected


@pytest.mark.asyncio
async def test_google_search_and_channels(account, monkeypatch):
    google = youtube_api.google
    monkeypatch.setattr(google, "session", {"refresh_token": "fake"})
    broken = False

    async def api(method, **params):
        if method == "search":
            return {"items": [{"id": {"videoId": "example1234"}}]}
        if method == "videos":
            return {"items": [{"id": "example1234", "snippet": {"title": "Example"},
                               "contentDetails": {"duration": "PT1H2M3S"}}]}
        assert method == "subscriptions" and params["mine"] == "true"
        if "pageToken" in params and broken:
            raise auth.GoogleError("failure")
        page = params.get("pageToken", "first")
        return {"nextPageToken": "second" if page == "first" else "",
                "items": [{"snippet": {"resourceId": {"channelId": page}, "title": page}}]}

    monkeypatch.setattr(google, "api", api)
    assert (await discovery.youtube_search("example", {"download": {}}))[0]["duration"] == 3723
    before = db.query_all("SELECT * FROM subscriptions")
    assert len(await youtube_api.channels()) == 2
    db.execute("UPDATE google_channels SET enabled=0 WHERE channel_id='first'")
    await youtube_api.channels()
    broken = True
    with pytest.raises(auth.GoogleError):
        await youtube_api.channels()
    assert dict(db.query_all("SELECT channel_id,enabled FROM google_channels")) == {"first": 0, "second": 1}
    assert before == db.query_all("SELECT * FROM subscriptions")
    db.execute("DELETE FROM google_channels")


def test_recognition_terms(monkeypatch):
    monkeypatch.setattr(knowledge, "match_entries", lambda *a, **kw: [
        {"source": "Example", "aliases": ["example", "123"], "target": "译名", "langs": {"ja": "テスト"}}])
    assert knowledge.recognition_terms({}, {}) == ["Example", "テスト"]
    assert knowledge.recognition_terms({}, {"translation": {"kb_enabled": False}}) == []


def test_auto_fusion(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path)
    monkeypatch.setattr(config, "WORK_DIR", tmp_path)
    (tmp_path / "clip").mkdir()
    (tmp_path / "clip/movie").touch()
    monkeypatch.setattr(db, "query_one", lambda *a: {"source_video": "movie"})
    monkeypatch.setattr(db, "video_to_dict", lambda x: x)
    monkeypatch.setattr(extractor, "probe_media", lambda *a: {"duration": 10})
    monkeypatch.setattr(extractor, "extraction_capabilities", lambda s: dict(embedded=False, fusion=True, ocr=True, asr=True))
    monkeypatch.setattr(extractor.ocr, "ocr_available", lambda: (True, "vision"))
    monkeypatch.setattr(knowledge, "recognition_terms", lambda *a: ["example"])
    monkeypatch.setattr(extractor, "_save_extraction", lambda *a: "test.srt")

    def recognize(path, settings, **kw):
        assert settings["recognition_terms"] == ["example"]
        return {"cues": [{"index": 1, "start_ms": 0, "end_ms": 1300, "text": "example"}]}

    monkeypatch.setattr(extractor.ocr, "extract_hardcoded_subtitles", recognize)
    monkeypatch.setattr(extractor.asr, "transcribe_video", recognize)
    settings = {"extract": {"prefer": "fusion"}}
    result = extractor.extract_source("clip", settings)
    assert result["method"] == "fusion" and result["cues"] == 1
    assert "recognition_terms" not in settings
    monkeypatch.setattr(extractor.ocr, "extract_hardcoded_subtitles", lambda *a, **kw: {"cues": []})
    result = extractor.extract_source("clip", settings)
    assert result["method"] == "asr" and not result["attempts"][0]["ok"]
    monkeypatch.setattr(extractor.asr, "transcribe_video", lambda *a, **kw: {"cues": []})
    with pytest.raises(extractor.ExtractError):
        extractor.extract_source("clip", settings)
