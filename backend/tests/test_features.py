"""Tests for knowledge bases, translation keywords, cookies import and subtitle extraction helpers."""
from __future__ import annotations

import json

import pytest

from app import asr, config, cookies, db, extractor, knowledge, ocr, settings_store
from app.subtitle import Cue


@pytest.fixture(scope="module", autouse=True)
def _init_db():
    db.init_db()
    yield


def _default_extract() -> dict:
    return settings_store.DEFAULT_SETTINGS["extract"]


def test_builtin_kpop_knowledge_base_seeded():
    kbs = knowledge.list_kbs()
    builtin = [k for k in kbs if k.get("is_builtin")]
    assert builtin, "expected the built-in K-pop knowledge base"
    kpop = next(k for k in builtin if "K-pop" in k["name"] or "Kpop" in k["name"])
    assert kpop["status"] == "ready"
    assert kpop["entry_count"] >= 80
    detail = knowledge.get_kb(kpop["id"])
    assert detail and len(detail["entries"]) == kpop["entry_count"]
    assert detail["categories"]
    bts = next(e for e in detail["entries"] if e["source"] == "BTS")
    assert bts["target"] == "防弹少年团"
    assert "방탄소년단" in bts["aliases"]
    # seeding is idempotent
    knowledge.seed_builtin_kbs()
    assert len(knowledge.list_kbs()) == len(kbs)


def test_kb_crud_and_match_rules():
    kb = knowledge.create_kb("测试知识库", ["TestLand", "TestLand", "测试领域"])
    assert kb["keywords"] == ["TestLand", "测试领域"]
    entry = knowledge.add_entry(
        kb["id"],
        source="Test Group",
        target="测试团体",
        category="团体",
        aliases=["테스트그룹", "TG"],
        note="用于单元测试",
    )
    assert entry["target"] == "测试团体"

    # Latin aliases require word boundaries: "Test Groups" must not match.
    hits = knowledge.match_entries("I really like Test Group!", limit=10)
    assert any(e["id"] == entry["id"] for e in hits)
    hits_plural = knowledge.match_entries("I really like Test Groups!", limit=10)
    assert all(e["id"] != entry["id"] for e in hits_plural)
    # CJK / Hangul aliases match as substrings.
    hits_ko = knowledge.match_entries("오늘 테스트그룹 무대", limit=10)
    assert any(e["id"] == entry["id"] for e in hits_ko)
    # Title hits rank higher than body hits.
    ranked = knowledge.match_entries("Test Group", title="Test Group comeback", limit=50)
    assert ranked[0]["id"] == entry["id"]
    assert ranked[0]["kb_name"] == "测试知识库"

    block = knowledge.kb_prompt_block([entry])
    assert "Test Group → 测试团体" in block and "테스트그룹" in block and "用于单元测试" in block

    assert knowledge.delete_entry(kb["id"], entry["id"]) is True
    assert knowledge.get_kb(kb["id"])["entry_count"] == 0
    assert knowledge.delete_kb(kb["id"]) is True
    assert knowledge.get_kb(kb["id"]) is None
    with pytest.raises(knowledge.KnowledgeError):
        knowledge.create_kb("  ", ["x"])
    with pytest.raises(knowledge.KnowledgeError):
        knowledge.add_entry(999999, source="a", target="b")


def test_build_translation_context_keywords_and_kb():
    class Cue:
        def __init__(self, text: str):
            self.text = text

    video = {"title": "BTS comeback interview", "description": "Kpop idols talk about their new album"}
    cues = [Cue("BTS is finally back with a new single."), Cue("방탄소년단 이야기")]

    settings_store.update_settings({"translation": {"keywords": ["Kpop", "Kpop", "  ", "韩娱"], "kb_enabled": True, "kb_max_entries": 5}})
    try:
        settings = settings_store.get_settings(include_secret=True)
        assert settings["translation"]["keywords"] == ["Kpop", "韩娱"]
        hints, entries = knowledge.build_translation_context(video, cues, settings)
        assert hints == ["Kpop", "韩娱"]
        assert 1 <= len(entries) <= 5
        assert any(e["target"] == "防弹少年团" for e in entries)

        # Disabling the KB stops entry injection but keeps keyword steering.
        settings_store.update_settings({"translation": {"kb_enabled": False}})
        settings2 = settings_store.get_settings(include_secret=True)
        hints2, entries2 = knowledge.build_translation_context(video, cues, settings2)
        assert hints2 == ["Kpop", "韩娱"]
        assert entries2 == []
    finally:
        settings_store.update_settings({"translation": {"keywords": [], "kb_enabled": True, "kb_max_entries": 40}})


def test_cookies_paste_save_and_clear():
    content = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tfake-sid-value\n"
        ".youtube.com\tTRUE\t/\tFALSE\t0\tPREF\tf6=40000000\n"
        ".google.com\tTRUE\t/\tTRUE\t0\tSID\tfake-google-sid\n"
    )
    try:
        with pytest.raises(cookies.CookieError):
            cookies.save_pasted("")
        with pytest.raises(cookies.CookieError):
            cookies.save_pasted("not a cookie file")
        with pytest.raises(cookies.CookieError):
            cookies.save_pasted(".example.com\tTRUE\t/\tFALSE\t0\tA\t1\n")

        stats = cookies.save_pasted(content)
        assert stats["ok"] is True
        assert stats["total"] == 3
        assert stats["youtube"] == 3
        assert stats["has_login"] is True

        status = cookies.cookie_status()
        assert status["configured"] is True
        assert status["mode"] == "file"
        assert status["using_managed_file"] is True
        assert status["stats"]["total"] == 3

        # Saved file is not world-readable.
        import os
        import stat
        path = status["managed_path"]
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    finally:
        cookies.clear_cookies()

    status_after = cookies.cookie_status()
    assert status_after["configured"] is False
    assert status_after["mode"] == "none"


def test_extract_settings_sanitize_and_capabilities():
    try:
        settings_store.update_settings(
            {"extract": {"prefer": "asr_first", "ocr_interval": 99, "ocr_min_confidence": 0.05, "ocr_placement": "cover", "asr_model": "nope"}}
        )
        ex = settings_store.get_settings()["extract"]
        assert ex["prefer"] == "asr_first"
        assert ex["ocr_interval"] == 3.0
        assert ex["ocr_min_confidence"] == 0.1
        assert ex["ocr_placement"] == "cover"
        assert ex["asr_model"] == "small"

        settings_store.update_settings({"extract": {"use_embedded": False, "use_ocr": False, "use_asr": False}})
        caps = extractor.extraction_capabilities(settings_store.get_settings(include_secret=True))
        assert caps["any"] is False
        assert caps["embedded"] is False and caps["ocr"] is False and caps["asr"] is False
        assert caps["ocr_engine"] in ("", "Apple Vision")

        with pytest.raises(extractor.ExtractError):
            extractor.extract_source("does-not-exist", settings_store.get_settings(include_secret=True))
    finally:
        settings_store.update_settings({"extract": _default_extract()})


def test_ocr_text_helpers():
    assert ocr._norm_text("  Hello\u00a0  World  ") == "Hello World"
    assert ocr._similar("Hello world!", "hello world") == 1.0
    assert ocr._similar("Hello world", "Completely different") < 0.5
    assert ocr._detect_language("안녕하세요 여러분") == "ko"
    assert ocr._detect_language("Welcome back to my channel") == "en"
    assert ocr._detect_language("今天我们来聊聊这个") == "zh"
    lines = [
        {"text": "Hello there", "conf": 0.9, "x": 0.3, "y": 0.10, "w": 0.4, "h": 0.06},
        {"text": "Second line", "conf": 0.8, "x": 0.3, "y": 0.16, "w": 0.4, "h": 0.06},
        {"text": "noise", "conf": 0.1, "x": 0.0, "y": 0.9, "w": 0.1, "h": 0.02},
    ]
    text, conf, box = ocr._frame_text(lines, 0.4)
    assert text == "Second line\nHello there"  # Vision y grows upward: higher line first
    assert 0.8 < conf < 0.9
    assert box and box["y0"] == pytest.approx(0.10)


def test_asr_segments_to_cues():
    cues = asr._segments_to_cues(
        [
            {"start": 0.0, "end": 2.0, "text": "  Hello world.  "},
            {"start": 2.0, "end": 2.0, "text": "Zero length segment"},
            {"start": 2.1, "end": 2.2, "text": "too short"},
            {"start": 3.0, "end": 3.0, "text": "   "},
        ]
    )
    assert len(cues) == 2
    assert cues[0]["index"] == 1 and cues[0]["text"] == "Hello world."
    assert cues[0]["start_ms"] == 0 and cues[0]["end_ms"] == 2000
    assert cues[1]["start_ms"] == 2000 and cues[1]["end_ms"] == 2800
    assert [c["index"] for c in cues] == [1, 2]

    long_parts = asr._split_long_segment(0.0, 10.0, "First sentence here. Second sentence here. Third one.", max_chars=20, max_dur=7.0)
    assert len(long_parts) >= 2
    assert long_parts[0][0] == 0.0
    assert abs(long_parts[-1][1] - 10.0) < 0.01
    assert "".join(p[2] for p in long_parts).replace(" ", "") == "Firstsentencehere.Secondsentencehere.Thirdone.".replace(" ", "")


def test_asr_api_configured_detection():
    try:
        settings_store.update_settings({"extract": {"asr_api_base_url": "https://api.example.com/v1", "asr_api_model": "whisper-1", "asr_api_key": ""}})
        assert settings_store.asr_api_configured() is False
        settings_store.update_settings({"extract": {"asr_api_key": "sk-test"}})
        assert settings_store.asr_api_configured() is True
        settings = settings_store.get_settings()
        assert settings["extract"]["asr_api_key_set"] is True
        assert "asr_api_key" not in settings["extract"]
        # Localhost endpoints work without a key.
        settings_store.update_settings({"extract": {"asr_api_base_url": "http://127.0.0.1:8000/v1", "clear_asr_api_key": True}})
        assert settings_store.asr_api_configured() is True
    finally:
        settings_store.update_settings({"extract": _default_extract()})


def test_extract_source_ocr_from_hardcoded_video():
    """End-to-end OCR extraction on a synthetic video with burned-in subtitles (macOS Vision)."""
    import subprocess
    import sys

    from app import config, extractor
    from app.utils import now_iso

    available, engine = ocr.ocr_available()
    if sys.platform != "darwin" or not available:
        pytest.skip(f"macOS Vision OCR unavailable ({engine})")
    if not config.BUNDLED_FONT.exists():
        pytest.skip("bundled font missing")

    vid = "test-ocr-hardcoded"
    lib = config.LIBRARY_DIR / vid
    src = lib / "source"
    src.mkdir(parents=True, exist_ok=True)
    out = src / "video.mp4"
    font = str(config.BUNDLED_FONT).replace("\\", "/").replace(":", "\\:")
    line1 = "Hello from the hardcoded subtitle"
    line2 = "Second line of dialogue"
    vf = (
        f"drawtext=fontfile='{font}':text='{line1}':fontcolor=white:fontsize=22:borderw=2:bordercolor=black:x=(w-text_w)/2:y=h-46:enable='between(t,0.4,2.4)',"
        f"drawtext=fontfile='{font}':text='{line2}':fontcolor=white:fontsize=22:borderw=2:bordercolor=black:x=(w-text_w)/2:y=h-46:enable='between(t,3.2,5.4)'"
    )
    cmd = [
        config.get_ffmpeg_bin(), "-y", "-v", "error",
        "-f", "lavfi", "-i", "color=c=0x102030:s=640x360:r=25:d=6",
        "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    assert proc.returncode == 0 and out.exists(), proc.stderr[-500:]

    ts = now_iso()
    db.execute(
        """INSERT INTO videos(video_id, title, url, status, source_video, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?)""",
        (vid, "OCR test video", "https://example.com/watch?v=ocr", "downloaded", "source/video.mp4", ts, ts),
    )
    try:
        settings = settings_store.get_settings(include_secret=True)
        settings["extract"].update({"ocr_interval": 0.4, "ocr_min_confidence": 0.4, "ocr_region": "bottom"})
        res = extractor.extract_source(vid, settings, method="ocr")
        assert res["method"] == "ocr"
        assert res["language"] == "en"
        assert res["cues"] >= 2
        assert res["meta"]["band"]["top"] > 0.75
        srt = (lib / res["file"]).read_text(encoding="utf-8")
        assert "Hello from the hardcoded subtitle" in srt
        assert "Second line of dialogue" in srt
        row = db.query_one("SELECT * FROM videos WHERE video_id=?", (vid,))
        assert row["source_subtitle_kind"] == "ocr"
        assert row["source_lang"] == "en"
        assert row["source_subtitle"] == res["file"]
        meta_path = lib / "source" / "subtitles" / "ocr" / "extract_meta.json"
        assert meta_path.exists()
        manifest = db.video_to_dict(row).get("manifest") or {}
        assert manifest["extraction"]["method"] == "ocr"
        assert manifest["source_kind"] == "ocr"
    finally:
        db.execute("DELETE FROM videos WHERE video_id=?", (vid,))
        import shutil
        shutil.rmtree(lib, ignore_errors=True)


def test_ocr_streaming_segments_and_progress():
    """Long videos are decoded + OCR'd in parallel segments from piped frames (no temp images)."""
    import shutil
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    from app import config

    available, engine = ocr.ocr_available()
    if sys.platform != "darwin" or not available:
        pytest.skip(f"macOS Vision OCR unavailable ({engine})")
    if not config.BUNDLED_FONT.exists():
        pytest.skip("bundled font missing")

    work = Path(tempfile.mkdtemp(prefix="tubelens_ocr_stream_"))
    before_work = set(p.name for p in config.WORK_DIR.glob("*")) if config.WORK_DIR.exists() else set()
    try:
        video = work / "clip.mp4"
        font = str(config.BUNDLED_FONT).replace("\\", "/").replace(":", "\\:")
        lines = [
            ("First streaming subtitle", 0.6, 5.4),
            ("Second streaming subtitle", 6.2, 11.4),
            ("Third streaming subtitle", 12.2, 17.4),
            ("Fourth streaming subtitle", 18.2, 23.4),
        ]
        vf = ",".join(
            f"drawtext=fontfile='{font}':text='{text}':fontcolor=white:fontsize=22:borderw=2:bordercolor=black:"
            f"x=(w-text_w)/2:y=h-46:enable='between(t,{a},{b})'"
            for text, a, b in lines
        )
        cmd = [
            config.get_ffmpeg_bin(), "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x102030:s=640x360:r=25:d=24",
            "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        assert proc.returncode == 0 and video.exists(), proc.stderr[-500:]

        settings = settings_store.get_settings(include_secret=True)
        settings["extract"].update({"ocr_interval": 0.2, "ocr_min_confidence": 0.4, "ocr_region": "bottom"})
        seen: list[tuple[float, str]] = []
        res = ocr.extract_hardcoded_subtitles(video, settings, progress_cb=lambda p, m: seen.append((p, m)))
        # 24s at one frame per 0.2s => ~120 frames, decoded by parallel segments.
        assert 114 <= res["stats"]["frames"] <= 126, res["stats"]["frames"]
        assert res["language"] == "en"
        assert len(res["cues"]) >= 4, res["cues"]
        joined = "\n".join(g["text"] for g in res["cues"])
        for text, _, _ in lines:
            assert text.split()[0] in joined
        assert any("并行解码" in m for _, m in seen), seen[:3]
        assert any("帧/秒" in m for _, m in seen)
        assert seen and seen[-1][0] == 100.0
        pcts = [p for p, _ in seen]
        assert pcts == sorted(pcts), "progress should be monotonic"
        # Streaming: no per-run temp directory is left behind under WORK_DIR.
        after_work = set(p.name for p in config.WORK_DIR.glob("*")) if config.WORK_DIR.exists() else set()
        assert after_work == before_work
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_chat_json_escalates_budget_on_truncated_reasoning():
    """Reasoning models that exhaust max_tokens on thinking get a larger budget instead of a scolding retry."""
    import asyncio

    from app import llm

    calls: list[int] = []

    class FakeClient:
        temperature = 0.2

        async def chat(self, msgs, *, temperature=None, max_tokens=4096, json_mode=True):
            calls.append(max_tokens)
            if len(calls) == 1:
                raise llm.LLMError(
                    "模型把输出额度用在了思考过程上，正文为空（达到 max_tokens 上限被截断）。",
                    retryable=True,
                    truncated=True,
                )
            return '{"ok": true}'

    res = asyncio.run(llm.chat_json(FakeClient(), [{"role": "user", "content": "x"}], max_tokens=1000, attempts=3, label="t"))
    assert res == {"ok": True}
    assert calls == [1000, 2000]

    # Non-truncation failures still go through the correction-prompt path.
    seen_msgs: list[list[dict[str, str]]] = []

    class BadJsonClient:
        temperature = 0.2

        async def chat(self, msgs, *, temperature=None, max_tokens=4096, json_mode=True):
            seen_msgs.append(list(msgs))
            return "not json"

    try:
        asyncio.run(llm.chat_json(BadJsonClient(), [{"role": "user", "content": "x"}], max_tokens=500, attempts=2, label="t"))
        raise AssertionError("expected LLMError")
    except llm.LLMError as exc:
        assert "不符合要求" in exc.message
    assert len(seen_msgs) == 2 and len(seen_msgs[1]) == 3
    assert "上一次输出不符合要求" in seen_msgs[1][-1]["content"]


def test_refine_ocr_cues_merges_rapid_fragments_and_extends_gaps():
    """Rapid one-frame OCR captions are merged into sentence-sized cues and short cues absorb following silence."""
    from app.ocr import _refine_ocr_cues

    # Simulated rapid captions sampled on a 0.685s grid (8+ cues, mostly one frame long).
    frag_texts = [
        "아니 왜 잠깐만", "다시 다시 다시", "아니 고개는 들어야지", "아니 잠깐 크크",
        "아니 좀 좀 이러고 이러고", "가만히 좀 기다리면 안 돼요?", "들어오거라", "아 웃지 말라고",
    ]
    cues = []
    t = 10_000
    for k, text in enumerate(frag_texts):
        dur = 685
        cues.append({"text": text, "start_ms": t, "end_ms": t + dur, "conf": 0.8, "boxes": []})
        t += dur + (200 if k in (1, 5) else 0)
    # An isolated one-frame cue followed by a long silence.
    cues.append({"text": "오케이 됐습니다", "start_ms": 60_000, "end_ms": 60_685, "conf": 0.8, "boxes": []})
    cues.append({"text": "다음 장면으로 넘어갑니다", "start_ms": 75_000, "end_ms": 77_500, "conf": 0.8, "boxes": []})

    refined, info = _refine_ocr_cues(cues, interval_s=0.685, duration_ms=90_000)
    assert info["merged_groups"] >= 2
    assert info["fragments_after"] < info["fragments_before"]
    # Every cue stays ordered, non-overlapping and within bounds.
    for a, b in zip(refined, refined[1:]):
        assert a["end_ms"] <= b["start_ms"], (a, b)
    assert refined[-1]["end_ms"] <= 90_000
    # Merged cues respect the duration / length caps and contain joined fragments.
    for c in refined:
        assert c["end_ms"] - c["start_ms"] <= 2600 + 900  # group span + possible gap extension
    merged = [c for c in refined if " " in c["text"]]
    assert merged, refined
    assert any("다시 다시 다시" in c["text"] and "잠깐만" in c["text"] for c in merged)
    # The isolated short cue was extended into the following silence (but not past the next cue).
    iso = next(c for c in refined if c["text"] == "오케이 됐습니다")
    assert iso["end_ms"] - iso["start_ms"] >= 900
    assert iso["end_ms"] < 75_000
    # Sentence-ending punctuation followed by a pause starts a new cue.
    assert any(c["text"].startswith("들어오거라") for c in refined)


def test_refine_ocr_cues_leaves_normal_captions_untouched():
    from app.ocr import _refine_ocr_cues

    cues = [
        {"text": "첫 번째 자막입니다", "start_ms": 1000, "end_ms": 3600, "conf": 0.9, "boxes": []},
        {"text": "두 번째 자막입니다", "start_ms": 4200, "end_ms": 7000, "conf": 0.9, "boxes": []},
        {"text": "세 번째 자막입니다", "start_ms": 7600, "end_ms": 10400, "conf": 0.9, "boxes": []},
        {"text": "네 번째 자막입니다", "start_ms": 11000, "end_ms": 13800, "conf": 0.9, "boxes": []},
    ]
    refined, info = _refine_ocr_cues(cues, interval_s=0.5, duration_ms=20_000)
    assert refined == cues
    assert info["merged_groups"] == 0 and info["extended"] == 0


def test_job_manager_runs_different_lanes_concurrently(monkeypatch):
    """Download / LLM / burn jobs live in separate lanes and run at the same time."""
    import asyncio

    from app import jobs

    async def scenario():
        monkeypatch.setattr(
            jobs, "lane_concurrency", lambda: {"download": 1, "llm": 1, "burn": 1, "extract": 1}
        )
        mgr = jobs.JobManager()
        active = {"now": 0, "peak": 0}

        async def fake_process(job_id):
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
            await asyncio.sleep(0.2)
            active["now"] -= 1

        monkeypatch.setattr(mgr, "_process", fake_process)
        await mgr.start()
        # Route one job into each of the three independent lanes.
        for job_type in ("download", "translate", "burn"):
            await mgr.queues[jobs.LANE_BY_TYPE[job_type]].put(0)
        await asyncio.sleep(0.08)
        snap = mgr.lane_snapshot()
        assert snap["download"]["busy"] == 1
        assert snap["llm"]["busy"] == 1
        assert snap["burn"]["busy"] == 1
        assert active["peak"] == 3, "download / translate / burn should overlap"
        for _ in range(100):
            if active["now"] == 0:
                break
            await asyncio.sleep(0.02)
        assert active["now"] == 0
        snap = mgr.lane_snapshot()
        assert all(v["busy"] == 0 and v["queued"] == 0 for v in snap.values())
        await mgr.stop()

    asyncio.run(scenario())
    assert jobs.LANE_BY_TYPE["review"] == "llm" and jobs.LANE_BY_TYPE["kb_build"] == "llm"
    assert jobs.LANE_BY_TYPE["extract"] == "extract"
    widths = jobs.lane_concurrency()
    assert set(widths) == {"download", "llm", "burn", "extract"}
    assert all(1 <= v <= 6 for v in widths.values())


def test_burn_encoder_attempts_and_videotoolbox_quality():
    from app import settings_store
    from app.media import _burn_attempts, _vt_quality

    assert _burn_attempts("auto") == [("videotoolbox", True), ("videotoolbox", False), ("x264", False)]
    assert _burn_attempts("x264") == [("x264", False)]
    assert _burn_attempts("videotoolbox")[0] == ("videotoolbox", True)
    assert _burn_attempts("weird") == [("x264", False)]
    assert 45 <= _vt_quality(28) < _vt_quality(18) < _vt_quality(14) <= 85
    st = settings_store.get_settings(include_secret=True)
    assert st["pipeline"]["burn_encoder"] in ("auto", "x264", "videotoolbox")
    assert set(st["pipeline"]["concurrency"]) == {"download", "llm", "burn", "extract"}


def test_ocr_per_cue_positions_use_group_boxes(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(ocr, "ocr_available", lambda: (True, "Vision"))
    monkeypatch.setattr(
        ocr, "probe_media",
        lambda _path: {"duration": 10.0, "width": 640, "height": 360, "video_codec": "h264"},
    )
    monkeypatch.setattr(ocr.config, "ffmpeg_decode_bin", lambda *_args: "ffmpeg")
    first_box = {"x0": 0.2, "x1": 0.4, "y0": 0.10, "y1": 0.16}
    second_box = {"x0": 0.6, "x1": 0.8, "y0": 0.30, "y1": 0.40}
    frames = (
        [("First long subtitle", 0.9, first_box)] * 4
        + [("", 0.0, None)]
        + [("Second long subtitle", 0.9, second_box)] * 5
    )
    monkeypatch.setattr(ocr, "_ocr_segment", lambda *_args: frames)
    result = ocr.extract_hardcoded_subtitles(
        Path("unused.mp4"),
        {"extract": {"ocr_interval": 0.5, "ocr_min_confidence": 0.4, "ocr_region": "bottom"}},
    )
    assert len(result["cues"]) == 2
    assert result["cues"][0]["pos"] == {"top": 0.9328, "bottom": 0.958, "cx": 0.3}
    assert result["cues"][1]["pos"] == {"top": 0.832, "bottom": 0.874, "cx": 0.7}


def test_translation_validation_rejects_unknown_and_duplicate_ids():
    from app import translator

    valid = {"translations": [{"id": 1, "text": "一"}, {"id": 2, "text": "二"}]}
    assert translator._validate_translations(valid, [1, 2]) == {1: "一", 2: "二"}
    with pytest.raises(ValueError, match="不属于本批次"):
        translator._validate_translations(
            {"translations": [*valid["translations"], {"id": 3, "text": "三"}]}, [1, 2]
        )
    with pytest.raises(ValueError, match="重复"):
        translator._validate_translations(
            {"translations": [{"id": 1, "text": "一"}, {"id": 1, "text": "重复"}, {"id": 2, "text": "二"}]},
            [1, 2],
        )


def test_fusion_positions_follow_reindexed_ocr_cues():
    raw = [{"index": 1, "start_ms": 1000, "end_ms": 2000, "text": "OCR", "pos": {"top": 0.7, "bottom": 0.8, "cx": 0.4}}]
    merged = extractor._merge_ocr_asr(
        [Cue(1, 1000, 2000, "OCR")], [Cue(1, 0, 500, "ASR")]
    )
    assert [c.text for c in merged] == ["ASR", "OCR"]
    assert extractor._remap_fusion_positions(raw, merged) == [
        {"index": 2, "top": 0.7, "bottom": 0.8, "cx": 0.4}
    ]


def test_extraction_keeps_previous_method_when_new_write_fails(tmp_path, monkeypatch):
    lib = tmp_path / "video"
    old_dir = lib / "source" / "subtitles" / "ocr"
    old_dir.mkdir(parents=True)
    old_srt = old_dir / "video.en.srt"
    old_srt.write_text("old usable subtitle", encoding="utf-8")
    real_write = extractor.atomic_write_text

    def fail_metadata(path, content):
        if path.name == "extract_meta.json":
            raise OSError("simulated metadata write failure")
        return real_write(path, content)

    monkeypatch.setattr(extractor, "atomic_write_text", fail_metadata)
    with pytest.raises(OSError, match="simulated"):
        extractor._save_extraction(
            "video", lib, {"manifest": {}}, "asr", "en", [Cue(1, 0, 1000, "new")], {}
        )
    assert old_srt.read_text(encoding="utf-8") == "old usable subtitle"


def test_embedded_capability_requires_ffprobe(monkeypatch):
    monkeypatch.setattr(extractor.config, "get_ffprobe_bin", lambda: None)
    caps = extractor.extraction_capabilities(
        {"extract": {"use_embedded": True, "use_ocr": False, "use_asr": False}}
    )
    assert caps["embedded"] is False and caps["any"] is False


def test_topic_rename_updates_video_denormalized_name():
    import asyncio

    from app import main
    from app.schemas import TopicIn
    from app.utils import now_iso

    ts = now_iso()
    db.execute("DELETE FROM videos WHERE video_id='topicrename1'")
    db.execute("DELETE FROM topics WHERE name IN ('改名前', '改名后')")
    topic_id = db.execute(
        "INSERT INTO topics(name, keywords, created_at, updated_at) VALUES('改名前', '[]', ?, ?)",
        (ts, ts),
    )
    db.execute(
        """INSERT INTO videos(video_id, topic_id, topic_name, title, url, status, created_at, updated_at)
           VALUES('topicrename1', ?, '改名前', '测试', 'https://youtu.be/topicrename1', 'ready', ?, ?)""",
        (topic_id, ts, ts),
    )
    try:
        asyncio.run(main.update_topic(topic_id, TopicIn(name="改名后", keywords=["测试"])))
        row = db.query_one("SELECT topic_name FROM videos WHERE video_id='topicrename1'")
        assert row["topic_name"] == "改名后"
    finally:
        db.execute("DELETE FROM videos WHERE video_id='topicrename1'")
        db.execute("DELETE FROM topics WHERE id=?", (topic_id,))


def test_review_and_manual_edit_keep_ocr_positions(monkeypatch):
    import asyncio
    import shutil
    from types import SimpleNamespace

    from app import main, pipeline, reviewer
    from app.schemas import SubtitleEditIn
    from app.subtitle import cues_to_srt
    from app.utils import now_iso

    vid = "editpos001"
    lib = config.LIBRARY_DIR / vid
    source_dir = lib / "source" / "subtitles" / "ocr"
    translation_dir = lib / "translation"
    source_dir.mkdir(parents=True, exist_ok=True)
    translation_dir.mkdir(parents=True, exist_ok=True)
    source_rel = "source/subtitles/ocr/video.en.srt"
    translation_rel = "translation/zh-Hans.srt"
    cues = [Cue(1, 0, 1000, "source")]
    (lib / source_rel).write_text(cues_to_srt(cues), encoding="utf-8")
    (lib / translation_rel).write_text(cues_to_srt([Cue(1, 0, 1000, "译文")]), encoding="utf-8")
    positions = [{"index": 1, "top": 0.7, "bottom": 0.8, "cx": 0.4}]
    (source_dir / "extract_meta.json").write_text(json.dumps({"cue_positions": positions}), encoding="utf-8")
    ts = now_iso()
    db.execute("DELETE FROM videos WHERE video_id=?", (vid,))
    db.execute(
        """INSERT INTO videos(video_id, title, url, status, source_subtitle, source_subtitle_kind,
           translated_srt, translated_ass, manifest_json, created_at, updated_at)
           VALUES(?, 'OCR 位置测试', 'https://youtu.be/editpos001', 'translated', ?, 'ocr', ?,
           'translation/zh-Hans.ass', '{}', ?, ?)""",
        (vid, source_rel, translation_rel, ts, ts),
    )
    seen_positions = []

    def fake_render(cues_, *_args, **kwargs):
        seen_positions.append(kwargs.get("positions"))
        return cues_to_srt(cues_), "fake ass"

    async def fake_review(*_args, **_kwargs):
        return SimpleNamespace(
            cues=[Cue(1, 0, 1000, "审校译文")],
            review={
                "reviewed_at": ts, "model": "test", "overall_score": 100, "passed": True,
                "scores": {}, "stats": {"issues_fixed": 0, "issues_open": 0},
            },
            report_md="report",
        )

    settings = settings_store.get_settings(include_secret=True)
    monkeypatch.setattr(pipeline, "get_settings", lambda **_kwargs: settings)
    monkeypatch.setattr(pipeline, "is_llm_configured", lambda _settings: True)
    monkeypatch.setattr(pipeline.LLMClient, "from_settings", lambda _settings: object())
    monkeypatch.setattr(pipeline, "_probe_dims", lambda _video: (1920, 1080))
    monkeypatch.setattr(pipeline, "_load_analysis", lambda *_args: {"summary": "测试"})
    monkeypatch.setattr(pipeline.knowledge, "build_translation_context", lambda *_args: ([], []))
    monkeypatch.setattr(pipeline, "review_subtitles", fake_review)
    monkeypatch.setattr(pipeline, "render_srt_and_ass", fake_render)
    monkeypatch.setattr(reviewer, "render_srt_and_ass", fake_render)
    try:
        asyncio.run(pipeline.execute_review({"video_id": vid}, lambda *_args, **_kwargs: None))
        asyncio.run(main.edit_subtitle(vid, SubtitleEditIn(index=1, text="手工译文")))
        with pytest.raises(main.HTTPException) as error:
            asyncio.run(main.edit_subtitle(vid, SubtitleEditIn(index=1, text="   ")))
        assert error.value.status_code == 400
        assert "手工译文" in (lib / translation_rel).read_text()
        expected = {1: {"top": 0.7, "bottom": 0.8, "cx": 0.4}}
        assert seen_positions == [expected, expected]
    finally:
        db.execute("DELETE FROM videos WHERE video_id=?", (vid,))
        shutil.rmtree(lib, ignore_errors=True)


def test_burn_validation_failure_preserves_previous_output(tmp_path, monkeypatch):
    from pathlib import Path

    from app import media

    source = tmp_path / "source.mp4"
    ass = tmp_path / "sub.ass"
    output = tmp_path / "output.mp4"
    source.write_bytes(b"source")
    ass.write_text("ass", encoding="utf-8")
    output.write_bytes(b"previous-good-output")

    class FakeProcess:
        def __init__(self, _cmd, *, cwd, **_kwargs):
            self.stdout = iter(())
            Path(cwd, "out.mp4").write_bytes(b"bad-new-output")

        def wait(self):
            return 0

    monkeypatch.setattr(media.config, "ffmpeg_has_libass", lambda: True)
    monkeypatch.setattr(media.config, "get_ffmpeg_bin", lambda: "ffmpeg")
    monkeypatch.setattr(media.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(
        media, "probe_media",
        lambda _path: {"duration": 1.0, "width": 640, "height": 360, "video_codec": "h264"},
    )
    with pytest.raises(media.MediaError, match="时长校验失败"):
        media.burn_subtitles(
            source, ass, output, duration=10.0, encoder="x264", source_info={"duration": 10.0},
            font_files=[],
        )
    assert output.read_bytes() == b"previous-good-output"


def test_serialized_active_job_matches_latest_stage_choice():
    from app import presenters
    from app.utils import json_dumps, now_iso

    vid = "activejob01"
    ts = now_iso()
    db.execute("DELETE FROM jobs WHERE video_id=?", (vid,))
    db.execute("DELETE FROM videos WHERE video_id=?", (vid,))
    db.execute(
        """INSERT INTO videos(video_id, title, url, status, source_subtitle_kind, manifest_json, created_at, updated_at)
           VALUES(?, '活跃任务测试', 'https://youtu.be/activejob01', 'downloaded', 'fusion', ?, ?, ?)""",
        (vid, json_dumps({"extraction": {"method": "fusion"}}), ts, ts),
    )
    first = db.execute(
        "INSERT INTO jobs(video_id, type, status, progress, stage, message, detail, created_at) VALUES(?, 'download', 'running', 0, '', '', '{}', ?)",
        (vid, ts),
    )
    second = db.execute(
        "INSERT INTO jobs(video_id, type, status, progress, stage, message, detail, created_at) VALUES(?, 'translate', 'queued', 0, '', '', '{}', ?)",
        (vid, ts),
    )
    try:
        row = db.query_one("SELECT * FROM videos WHERE video_id=?", (vid,))
        serialized = presenters.serialize_video(row)
        assert first < second
        assert serialized["active_job"]["id"] == second
        assert serialized["stages"]["translate"]["job"]["id"] == second
        assert serialized["extraction"] == {"method": "fusion"}
    finally:
        db.execute("DELETE FROM jobs WHERE video_id=?", (vid,))
        db.execute("DELETE FROM videos WHERE video_id=?", (vid,))


def test_audio_split_failure_never_returns_partial_transcript(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    def run(cmd, **kwargs):
        output = Path(cmd[-1])
        if output.name == "part_01.m4a":
            return SimpleNamespace(returncode=1, stderr="test failure")
        with output.open("wb") as f:
            f.truncate(23 * 1024 * 1024)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(asr.config, "get_ffmpeg_bin", lambda: "ffmpeg")
    monkeypatch.setattr(asr.subprocess, "run", run)
    monkeypatch.setattr(asr, "probe_media", lambda _: {"duration": 3000})
    with pytest.raises(asr.ASRError, match="第 2 段"):
        asr._extract_audio_chunks(tmp_path / "video.mp4", tmp_path)


def test_fusion_matches_overlap_rule_for_unsorted_nested_cues():
    import random

    rng = random.Random(42)
    cues = [Cue(i, start, start + rng.randrange(100, 6000), str(i))
            for i, start in enumerate(rng.choices(range(100000), k=200))]
    ocr_cues, asr_cues = cues[:100], cues[100:]
    expected = ocr_cues + [
        a for a in asr_cues
        if not any(a.end_ms > o.start_ms + 400 and a.start_ms < o.end_ms - 400 for o in ocr_cues)
    ]
    result = extractor._merge_ocr_asr(ocr_cues, asr_cues)
    assert sorted(c.text for c in result) == sorted(c.text for c in expected)
