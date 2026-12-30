"""Tests for repairing recognition slips in the source using the knowledge base."""
from __future__ import annotations

from app import reviewer
from app.subtitle import Cue

KB = [
    {"source": "RESCENE", "target": "리센느", "aliases": [], "langs": {}, "note": "韩国女团"},
    {"source": "방탄소년단", "target": "防弹少年团", "aliases": ["BTS"], "langs": {}, "note": ""},
]


def test_near_miss_is_repaired():
    src = [Cue(1, 0, 1000, "I love RESCEEN")]
    cues, fixes = reviewer.correct_source_with_kb(src, KB)
    assert cues[0].text == "I love RESCENE"
    assert fixes and fixes[0]["status"] == "fixed"


def test_exact_term_is_left_alone():
    src = [Cue(1, 0, 1000, "I love RESCENE")]
    cues, fixes = reviewer.correct_source_with_kb(src, KB)
    assert cues[0].text == "I love RESCENE"
    assert fixes == []


def test_official_name_in_note_counts_as_standard():
    src = [Cue(1, 0, 1000, "RESCENE is back")]
    zh = [Cue(1, 0, 1000, "RESCENE 回来了")]
    kb = [{"source": "RESCENE", "target": "리센느", "aliases": [], "langs": {}, "note": "官方中文名「RESCENE」"}]
    issues, stats = reviewer.check_terminology(src, zh, kb)
    assert stats["hits"] == 1
    assert issues == []
