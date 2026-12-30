"""Unit tests for subtitle parsing, reflow, simplification and programmatic checks."""
from __future__ import annotations

from app.subtitle import (
    Cue,
    check_programmatic,
    cues_to_ass,
    cues_to_srt,
    cues_to_vtt,
    format_srt_time,
    parse_srt,
    parse_vtt,
    reflow_text,
    text_width,
    to_simplified,
    traditional_chars,
)

SRT = """1
00:00:01,000 --> 00:00:03,500
Hello <i>world</i> &amp; friends.

2
00:00:04,000 --> 00:00:06,250
Second line.
"""


def test_parse_srt_and_formats():
    cues = parse_srt(SRT)
    assert len(cues) == 2
    assert cues[0].text == "Hello world & friends."
    assert cues[0].start_ms == 1000 and cues[0].end_ms == 3500
    assert format_srt_time(3_723_004) == "01:02:03,004"
    assert cues_to_srt(cues).startswith("1\n00:00:01,000 --> 00:00:03,500\n")
    assert cues_to_vtt(cues).startswith("WEBVTT\n")
    ass = cues_to_ass(cues, font_size=52, video_width=1920, video_height=1080)
    # Default Chinese font is PingFang SC (Apple 苹方) as requested.
    assert "Style: Default,PingFang SC,52" in ass
    assert ",&H99000000,-1," in ass  # Bold=-1 maps to PingFang Semibold
    assert "Dialogue: 0,0:00:01.00,0:00:03.50,Default" in ass


def test_ass_layout_for_burned_in_subtitles():
    cues = parse_srt(SRT)
    above = cues_to_ass(
        cues, font_size=52, video_width=1920, video_height=1080,
        layout={"placement": "above", "band_top": 0.85, "band_bottom": 0.91},
    )
    cover = cues_to_ass(
        cues, font_size=52, video_width=1920, video_height=1080,
        layout={"placement": "cover", "band_top": 0.85, "band_bottom": 0.91},
    )
    plain = cues_to_ass(cues, font_size=52, video_width=1920, video_height=1080)
    def margin_v(ass_text: str) -> int:
        line = [ln for ln in ass_text.splitlines() if ln.startswith("Style: Default")][0]
        return int(line.split(",")[21])
    assert margin_v(above) > margin_v(plain)  # translation sits above the original band
    assert margin_v(above) > margin_v(cover)  # cover mode sits lower, on the original band
    # A band very close to the bottom edge places cover text below the default margin.
    cover_low = cues_to_ass(
        cues, font_size=52, video_width=1920, video_height=1080,
        layout={"placement": "cover", "band_top": 0.94, "band_bottom": 0.965},
    )
    assert margin_v(cover_low) < margin_v(plain)
    # Portrait video uses 1080x1920 play resolution.
    vertical = cues_to_ass(cues, font_size=52, video_width=1080, video_height=1920)
    assert "PlayResX: 1080" in vertical and "PlayResY: 1920" in vertical


def test_parse_vtt_with_rolling_auto_captions():
    vtt = """WEBVTT

00:00:00.000 --> 00:00:02.000 align:start position:0%
hello<00:00:00.500><c> world</c>

00:00:02.000 --> 00:00:04.000
hello world
again

00:00:04.000 --> 00:00:06.000
again
final line
"""
    cues = parse_vtt(vtt, dedupe=True)
    texts = [c.text for c in cues]
    assert texts == ["hello world", "again", "final line"]


def test_reflow_respects_width_and_common_words():
    text = "在阳光永远照不到的深海里，超过75%的动物都能自己发光。"
    out = reflow_text(text, max_chars=18, max_lines=2)
    lines = out.split("\n")
    assert len(lines) == 2
    assert all(text_width(ln) <= 18.01 for ln in lines)
    assert "自己" in out
    # Explicit short lines are kept untouched.
    assert reflow_text("第一行\n第二行", 18, 2) == "第一行\n第二行"
    # No leading punctuation.
    out2 = reflow_text("这是一个很长很长的句子，我们需要在标点处断行，而不是把标点放在下一行开头。", 18, 2)
    for ln in out2.split("\n"):
        assert not ln.startswith(("，", "。", "、", "！", "？"))


def test_simplified_conversion():
    assert to_simplified("這個視頻軟件的翻譯品質很好") == "这个视频软件的翻译品质很好"
    assert "這" in traditional_chars("這個視頻")
    assert traditional_chars("这个视频") == []


def test_programmatic_checks_detect_issues():
    source = parse_srt(
        """1
00:00:01,000 --> 00:00:02,000
In 1999, about 75% of people joined.

2
00:00:03,000 --> 00:00:04,000
Second cue with a normal length.

3
00:00:04,500 --> 00:00:06,000
Third cue.
"""
    )
    zh = [
        Cue(1, 1000, 2000, "1999 年，大约四分之三的人加入了。"),  # long CPS, missing 75%? 75% missing
        Cue(2, 3000, 4000, "這是一條非常非常長的中文字幕句子，它明顯超過了每行十八個漢字的上限，需要被標記出來。"),
        Cue(3, 4500, 6000, "第三句。"),
    ]
    issues, stats = check_programmatic(
        source, zh, {"max_chars_per_line": 18, "max_lines": 2, "max_cps": 9.0, "min_duration": 0.8}
    )
    cats = {i["category"] for i in issues}
    assert "readability" in cats
    assert "chinese" in cats
    assert "accuracy" in cats
    assert stats["long_lines"] >= 1
    assert stats["traditional_cues"] >= 1
    assert stats["missing_numbers"] >= 1
    assert stats["fast_cues"] >= 1


def test_programmatic_checks_clean():
    source = [
        Cue(1, 0, 3000, "Hello world."),
        Cue(2, 3200, 6500, "This is fine."),
    ]
    zh = [
        Cue(1, 0, 3000, "你好，世界。"),
        Cue(2, 3200, 6500, "这样很好。"),
    ]
    issues, stats = check_programmatic(
        source, zh, {"max_chars_per_line": 18, "max_lines": 2, "max_cps": 9.0, "min_duration": 0.8}
    )
    assert issues == []
    assert stats["timing_mismatch"] == 0


def test_programmatic_number_check_accepts_chinese_numerals_and_skips_ocr_sources():
    cfg = {"max_chars_per_line": 18, "max_lines": 2, "max_cps": 9.0, "min_duration": 0.8}
    # Chinese numerals count as keeping the source number ("第二季" keeps 2, "两周" keeps 2).
    source = [Cue(1, 0, 3000, "Season 2, see you in 2 weeks")]
    zh = [Cue(1, 0, 3000, "第二季，两周后见")]
    issues, stats = check_programmatic(source, zh, cfg)
    assert stats["missing_numbers"] == 0
    assert not [i for i in issues if "未在译文中出现" in i["problem"]]

    # OCR'd source text: stray digits from on-screen graphics are not flagged.
    source = [Cue(1, 0, 3000, "Like me 0 9-6 02 83"), Cue(2, 3200, 6200, "그냥 그래요 770")]
    zh = [Cue(1, 0, 3000, "就像我一样"), Cue(2, 3200, 6200, "就这样吧")]
    issues, stats = check_programmatic(source, zh, cfg, source_kind="ocr")
    assert stats["missing_numbers"] == 0
    assert not [i for i in issues if "未在译文中出现" in i["problem"]]
    # Same text from a manual subtitle still reports the missing numbers.
    _, stats_manual = check_programmatic(source, zh, cfg, source_kind="manual")
    assert stats_manual["missing_numbers"] >= 1


def test_auto_caption_rolling_overlaps_are_clamped():
    """Rolling auto captions overlap by design; after dedupe each cue ends before the next starts."""
    from app.subtitle import clamp_rolling_timings

    srt = """1
00:00:00,079 --> 00:00:04,559
hello world

2
00:00:02,720 --> 00:00:06,239
hello world
this is a test

3
00:00:04,559 --> 00:00:08,960
this is a test
final line
"""
    cues = parse_srt(srt, dedupe=True)
    assert [c.text for c in cues] == ["hello world", "this is a test", "final line"]
    # No cue overlaps the next one; ends are trimmed to just before the next start.
    for a, b in zip(cues, cues[1:]):
        assert a.end_ms <= b.start_ms - 29
    assert cues[0].end_ms == cues[1].start_ms - 30
    assert cues[-1].end_ms == 8960  # last cue keeps its original end
    # Non-auto parsing keeps original timings untouched.
    raw = parse_srt(srt, dedupe=False)
    assert raw[0].end_ms == 4559
    # The translation is clamped identically so timelines stay aligned.
    zh = parse_srt("""1
00:00:00,079 --> 00:00:04,559
你好世界

2
00:00:02,720 --> 00:00:06,239
这是一个测试

3
00:00:04,559 --> 00:00:08,960
最后一句
""", dedupe=False)
    clamp_rolling_timings(zh)
    assert [(c.start_ms, c.end_ms) for c in zh] == [(c.start_ms, c.end_ms) for c in cues]
