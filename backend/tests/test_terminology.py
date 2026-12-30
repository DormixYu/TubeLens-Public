"""Tests for knowledge-base terminology review."""
from __future__ import annotations

from app import reviewer
from app.subtitle import Cue

KB = [
    {"source": "RESCENE", "target": "리센느", "aliases": [], "langs": {}},
    {"source": "방탄소년단", "target": "防弹少年团", "aliases": ["BTS"], "langs": {"en": "BTS"}},
]


def test_untranslated_term_is_replaced():
    src = [Cue(1, 0, 1000, "I love RESCENE and 방탄소년단")]
    zh = [Cue(1, 0, 1000, "我喜欢 RESCENE 和 방탄소년단")]
    issues, stats = reviewer.check_terminology(src, zh, KB)
    assert stats["hits"] == 2
    assert stats["fixed"] == 2
    assert zh[0].text == "我喜欢 리센느 和 防弹少年团"
    assert all(i["status"] == "fixed" for i in issues)


def test_standard_translation_passes():
    src = [Cue(1, 0, 1000, "BTS is back")]
    zh = [Cue(1, 0, 1000, "防弹少年团回来了")]
    issues, stats = reviewer.check_terminology(src, zh, KB)
    assert stats["hits"] == 1
    assert issues == []


def test_other_translation_is_reported_open():
    src = [Cue(1, 0, 1000, "RESCENE comeback")]
    zh = [Cue(1, 0, 1000, "瑞森回来了")]
    issues, stats = reviewer.check_terminology(src, zh, KB)
    assert stats["open"] == 1
    assert issues[0]["category"] == "terminology"
    assert issues[0]["suggestion"] == "리센느"
    assert zh[0].text == "瑞森回来了"
