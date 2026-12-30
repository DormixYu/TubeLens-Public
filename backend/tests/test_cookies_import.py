"""Tests for cookie import formats and settings path self-healing."""
from __future__ import annotations

import json

import pytest

from app import config, cookies, db, settings_store


@pytest.fixture(scope="module", autouse=True)
def _init_db():
    db.init_db()
    yield


def test_paste_accepts_browser_cookie_header():
    header = "Cookie: SID=abc123; HSID=def456; LOGIN_INFO=xyz; PREF=f6=40000000"
    try:
        stats = cookies.save_pasted(header)
        assert stats["ok"] is True
        assert stats["total"] == 4
        assert stats["has_login"] is True
        built = cookies.youtube_cookie_header()
        assert "SID=abc123" in built and "LOGIN_INFO=xyz" in built
    finally:
        cookies.clear_cookies()


def test_paste_accepts_json_export():
    payload = json.dumps(
        [
            {"name": "SID", "value": "abc", "domain": ".youtube.com", "path": "/", "secure": True, "expirationDate": 0},
            {"name": "LOGIN_INFO", "value": "li", "domain": "youtube.com", "path": "/", "secure": True},
            {"name": "PREF", "value": "f1=1", "domain": ".google.com", "path": "/", "secure": False},
        ]
    )
    try:
        stats = cookies.save_pasted(payload)
        assert stats["total"] == 3
        assert stats["youtube"] == 3
        assert stats["has_login"] is True
    finally:
        cookies.clear_cookies()


def test_paste_rejects_garbage():
    with pytest.raises(cookies.CookieError):
        cookies.save_pasted("hello world")
    with pytest.raises(cookies.CookieError):
        cookies.save_pasted("justone=1")


def test_paste_preserves_http_only_netscape_cookies():
    content = (
        "# Netscape HTTP Cookie File\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tSID\thttp-only-sid\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\thttp-only-login\n"
    )
    try:
        stats = cookies.save_pasted(content)
        assert stats["total"] == 2 and stats["youtube"] == 2
        assert stats["has_login"] is True
        saved = config.cookies_file_path().read_text(encoding="utf-8")
        assert "#HttpOnly_.youtube.com" in saved
        header = cookies.youtube_cookie_header()
        assert "SID=http-only-sid" in header and "LOGIN_INFO=http-only-login" in header
    finally:
        cookies.clear_cookies()


def test_paste_preserves_mixed_http_only_and_regular_cookies():
    content = (
        ".youtube.com\tTRUE\t/\tTRUE\t0\tPREF\tf1=1\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tmixed-sid\n"
    )
    try:
        stats = cookies.save_pasted(content)
        assert stats["total"] == 2 and stats["has_login"] is True
    finally:
        cookies.clear_cookies()


def test_app_bundle_path_is_none_when_running_from_source():
    assert cookies.app_bundle_path() is None


def test_terminal_export_rejects_browser_command_injection(monkeypatch):
    import asyncio
    import sys

    from fastapi import HTTPException

    from app import main
    from app.schemas import CookiesBrowserIn

    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(main.cookies_export_via_terminal(
            CookiesBrowserIn(browser='chrome"; do script "touch /tmp/nope')
        ))
    assert exc_info.value.status_code == 400


def test_heal_cookie_path_repoints_to_managed_file():
    try:
        cookies.save_pasted(".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tsid-value\n")
        managed = config.cookies_file_path()
        settings_store.update_settings(
            {"download": {"cookies_mode": "file", "cookies_file": "/nonexistent/old/path/cookies.txt"}}
        )
        status = cookies.cookie_status()
        assert status["configured"] is True
        assert status["using_managed_file"] is True
        assert status["stats"]["path"] == str(managed)
    finally:
        cookies.clear_cookies()
