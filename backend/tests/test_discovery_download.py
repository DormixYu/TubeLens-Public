"""Tests for discovery scoring/filtering, downloader helpers and error mapping."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from app.discovery import _passes_filters, build_queries, friendly_ytdlp_error, score_entry
from app.downloader import _download_args, _sub_lang_from_name, pick_source_subtitle


def _topic(**over):
    t = {
        "name": "AI 前沿",
        "keywords": ["AI agents", "large language models"],
        "exclude_keywords": ["shorts", "reaction"],
        "min_duration": 120,
        "max_duration": 3600,
        "min_views": 1000,
        "upload_within_days": 0,
        "max_results": 12,
        "sort_by": "relevance",
    }
    t.update(over)
    return t


def test_build_queries():
    assert build_queries(_topic()) == ["AI agents", "large language models", "AI agents large language models"]
    assert build_queries(_topic(keywords=["solo"])) == ["solo"]
    assert build_queries(_topic(keywords=["a", "b", "c", "d"])) == ["a", "b", "c"]


def test_filters_exclude_and_duration():
    t = _topic()
    assert not _passes_filters({"title": "AI agents reaction video", "duration": 600}, t)
    assert not _passes_filters({"title": "AI agents", "duration": 60}, t)
    assert not _passes_filters({"title": "AI agents", "duration": 600, "view_count": 10}, t)
    assert _passes_filters({"title": "AI agents", "duration": 600, "view_count": 50000}, t)


def test_score_rewards_keyword_hits_and_engagement():
    t = _topic()
    strong = {"title": "AI agents clearly explained", "channel": "Lab", "view_count": 2_000_000, "duration": 600, "channel_is_verified": True}
    weak = {"title": "Random vlog", "channel": "Vlog", "view_count": 2_000, "duration": 600}
    s1, reasons1 = score_entry(strong, t, 0)
    s2, reasons2 = score_entry(weak, t, 5)
    assert s1 > s2 + 20
    assert any("标题命中关键词" in r for r in reasons1)
    assert any("播放" in r for r in reasons1)
    assert 0 <= s2 <= 100 and 0 <= s1 <= 100


def test_download_args_cover_quality_and_assets():
    settings = {"download": {"cookies_mode": "none", "proxy": "", "retries": 3}}
    args = _download_args(settings, Path("/tmp/out"), "https://www.youtube.com/watch?v=x")
    joined = " ".join(args)
    assert "bv*+ba/b" in joined
    assert "--merge-output-format mp4" in joined
    assert "--write-subs" in joined and "--write-auto-subs" not in args
    assert "--write-thumbnail" in joined
    assert "--write-info-json" in joined and "--write-description" in joined
    assert "--convert-subs srt" in joined
    assert "-o /tmp/out/video.%(ext)s" in joined


def test_download_args_cookies_and_proxy():
    settings = {"download": {"cookies_mode": "browser", "cookies_browser": "chrome", "proxy": "http://127.0.0.1:7890", "retries": 2}}
    args = _download_args(settings, Path("/tmp/out"), "https://www.youtube.com/watch?v=x")
    assert "--cookies-from-browser" in args and "chrome" in args
    assert "--proxy" in args and "http://127.0.0.1:7890" in args


def test_source_subtitle_preference():
    manual = [("en", Path("/x/video.en.srt")), ("es", Path("/x/video.es.srt"))]
    auto = [("en", Path("/x/auto/video.en.srt"))]
    info = {"language": "en", "subtitles": {"en": [], "es": []}, "automatic_captions": {"en": []}}
    picked = pick_source_subtitle(manual, auto, info, "auto")
    assert picked and picked[0] == "en" and picked[2] == "manual"
    picked_es = pick_source_subtitle(manual, auto, info, "es")
    assert picked_es and picked_es[0] == "es" and picked_es[2] == "manual"
    # Without uploader subtitles, auto captions are used as fallback.
    picked_auto = pick_source_subtitle([], auto, {"language": "en", "automatic_captions": {"en": []}}, "auto")
    assert picked_auto and picked_auto[2] == "auto"
    assert _sub_lang_from_name(Path("video.zh-Hans.srt")) == "zh-Hans"


def test_friendly_errors():
    msg = friendly_ytdlp_error("ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies-from-browser or --cookies")
    assert "登录验证" in msg and "Cookies" in msg
    assert "私有视频" in friendly_ytdlp_error("ERROR: Private video. Sign in if you've been granted access")
    assert "会员专属" in friendly_ytdlp_error("ERROR: Join this channel to get access to members-only content")
    assert "网络连接失败" in friendly_ytdlp_error("ERROR: Unable to download webpage: timed out")


def test_download_args_parallel_chunks_and_fragments():
    settings = {"download": {"cookies_mode": "none", "retries": 3, "concurrent_fragments": 8, "http_chunk_size_mb": 20}}
    args = _download_args(settings, Path("/tmp/out"), "https://www.youtube.com/watch?v=x")
    # yt-dlp fallback path still receives fragment/chunk hints for DASH/HLS.
    assert "--http-chunk-size" in args and "20M" in args
    assert "--concurrent-fragments" in args and "8" in args
    off = {"download": {"cookies_mode": "none", "retries": 3, "concurrent_fragments": 1, "http_chunk_size_mb": 0}}
    args_off = _download_args(off, Path("/tmp/out"), "https://www.youtube.com/watch?v=x")
    assert "--http-chunk-size" not in args_off
    assert "--concurrent-fragments" not in args_off
    # yt-dlp common args always enable the JS runtime so YouTube exposes formats.
    assert "--js-runtimes" in args and "node" in args


def test_parallel_downloader_reports_and_writes_ranges():
    """The built-in ranged downloader fetches chunks concurrently and reassembles them byte-exact."""
    import asyncio
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from app import parallel

    payload = bytes(range(256)) * 4096  # 1 MiB deterministic data

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            rng = self.headers.get("Range")
            if not rng or not rng.startswith("bytes="):
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            start_s, end_s = rng[6:].split("-", 1)
            start = int(start_s)
            end = int(end_s) if end_s else len(payload) - 1
            end = min(end, len(payload) - 1)
            body = payload[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    work = Path(tempfile.mkdtemp(prefix="tubelens_parallel_"))
    try:
        dest = work / "media.bin"
        seen: list[tuple[int, int]] = []

        async def run():
            return await parallel.parallel_download(
                f"http://127.0.0.1:{port}/media",
                {"User-Agent": "test"},
                dest,
                workers=4,
                chunk_size=256 * 1024,
                retries=1,
                progress_cb=lambda done, total: seen.append((done, total)),
            )

        res = asyncio.run(run())
        assert res["total"] == len(payload)
        assert res["chunks"] == len(payload) // (256 * 1024)
        assert dest.read_bytes() == payload
        assert seen and seen[-1] == (len(payload), len(payload))

        # A server that ignores Range must be reported as unsupported so callers can fall back.
        async def run_no_range():
            return await parallel.parallel_download(
                f"http://127.0.0.1:{port}/media", {}, dest, workers=2, chunk_size=256 * 1024,
            )

        class NoRange(Handler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server.RequestHandlerClass = NoRange
        with pytest.raises(parallel.ParallelError) as excinfo:
            asyncio.run(run_no_range())
        assert excinfo.value.unsupported is True
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(work, ignore_errors=True)


def test_parallel_downloader_retries_failed_chunks_in_extra_passes(monkeypatch):
    """One unlucky chunk must not abort the whole transfer; it is retried in a later pass."""
    import asyncio
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from app import parallel

    payload = bytes(range(256)) * 4096  # 1 MiB
    chunk = 256 * 1024

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            rng = self.headers.get("Range") or ""
            start_s, end_s = rng[6:].split("-", 1)
            start = int(start_s)
            end = min(int(end_s) if end_s else len(payload) - 1, len(payload) - 1)
            body = payload[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    work = Path(tempfile.mkdtemp(prefix="tubelens_parallel_retry_"))
    try:
        dest = work / "media.bin"
        orig = parallel._fetch_chunk
        state = {"failures": 0}

        async def flaky(client, url, headers, d, start, end, retries):
            if start == chunk and state["failures"] == 0:
                state["failures"] += 1
                raise parallel.ParallelError("模拟分片失败")
            return await orig(client, url, headers, d, start, end, retries)

        monkeypatch.setattr(parallel, "_fetch_chunk", flaky)

        async def run():
            return await parallel.parallel_download(
                f"http://127.0.0.1:{port}/media", {}, dest, workers=2, chunk_size=chunk, retries=0,
            )

        res = asyncio.run(run())
        assert state["failures"] == 1
        assert res["total"] == len(payload) and res["chunks"] == 4
        assert dest.read_bytes() == payload
    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(work, ignore_errors=True)
