"""Tests for aligning a raw source timeline to merged translated cues."""
from __future__ import annotations

from app.subtitle import Cue, align_source_to_translation, extend_cue_durations, merge_sentence_cues, minimize_punctuation


def test_align_joins_source_lines_inside_each_translated_cue():
    source = [Cue(1, 0, 1000, "A"), Cue(2, 1000, 2000, "B"), Cue(3, 2500, 3500, "C")]
    zh = [Cue(1, 0, 2000, "甲乙"), Cue(2, 2500, 3500, "丙")]
    out = align_source_to_translation(source, zh)
    assert len(out) == len(zh)
    assert out[0].text == "A B"
    assert out[1].text == "C"
    assert out[0].start_ms == 0 and out[0].end_ms == 2000


def test_merged_translation_keeps_reviewable_pairing():
    raw = [Cue(1, 0, 1000, "我们今天要聊的是，"), Cue(2, 1000, 2000, "这个视频到底讲了什么。"), Cue(3, 2500, 3500, "你觉得呢？")]
    merged = merge_sentence_cues(list(raw), max_chars=26, max_lines=2, min_dur_ms=1200)
    assert len(merged) == 2
    aligned = align_source_to_translation(raw, merged)
    assert len(aligned) == len(merged)
    assert aligned[0].text.startswith("我们今天要聊的是")
    assert minimize_punctuation(merged[0].text) == "我们今天要聊的是 这个视频到底讲了什么"


def test_duration_extension_never_crosses_next_cue():
    cues = [Cue(1, 0, 100, "短句"), Cue(2, 200, 500, "下一句")]
    extended = extend_cue_durations(cues, min_dur_ms=1200)
    assert extended[0].end_ms <= extended[1].start_ms - 40
    assert extended[0].end_ms > extended[0].start_ms


def test_sentence_merge_minimum_duration_never_crosses_next_cue():
    cues = [
        Cue(1, 0, 100, "第一句。"),
        Cue(2, 200, 300, "第二句。"),
        Cue(3, 400, 500, "第三句。"),
    ]
    merged = merge_sentence_cues(cues, min_dur_ms=1200)
    for cur, nxt in zip(merged, merged[1:]):
        assert cur.end_ms <= nxt.start_ms - 40
        assert cur.end_ms > cur.start_ms
