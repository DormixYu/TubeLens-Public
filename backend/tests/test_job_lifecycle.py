"""Regression tests for queue ownership, subprocesses and library polling."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import config, db, downloader, jobs, main, parallel, presenters, seed_demo, utils


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "jobs.db")
    db.init_db()


@pytest.mark.asyncio
async def test_pause_survives_restart_and_history_limit():
    manager = jobs.JobManager()
    jid = (await manager.enqueue(None, "download"))["job_id"]
    assert manager.request_pause(jid)["ok"]
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    db.execute("INSERT INTO jobs(type,status,created_at,finished_at) VALUES('download','failed',?,?)", (old, old))
    assert manager.recover_on_startup() == []
    assert presenters.list_jobs(limit=1)[0]["status"] == "paused"
    assert presenters.get_stats()["failed_jobs"] == 0


@pytest.mark.asyncio
async def test_concurrency_reduction_retires_busy_workers(monkeypatch):
    manager = jobs.JobManager()
    widths = {"download": 2}
    monkeypatch.setattr(jobs, "lane_concurrency", lambda: widths.copy())
    release = asyncio.Event()
    started = asyncio.Queue()

    async def process(jid):
        await started.put(jid)
        await release.wait()

    monkeypatch.setattr(manager, "_process", process)
    await manager.start()
    try:
        queue = manager.queues["download"]
        for jid in (1, 2):
            await queue.put(jid)
        for _ in range(2):
            await asyncio.wait_for(started.get(), 2)
        widths["download"] = 1
        await manager.apply_concurrency()
        release.set()
        await asyncio.wait_for(queue.join(), 2)
        assert manager.lane_snapshot()["download"]["workers"] == 1
    finally:
        await manager.stop()


@pytest.mark.asyncio
async def test_kb_dedup_checks_all_builds(monkeypatch):
    monkeypatch.setattr(main, "is_llm_configured", lambda _: True)
    monkeypatch.setattr(main, "manager", jobs.JobManager())
    await main._enqueue_kb_build(101)
    second = await main._enqueue_kb_build(102)
    repeated = await main._enqueue_kb_build(102)
    assert repeated == {"already_active": True, "job_id": second["job_id"]}


@pytest.mark.asyncio
async def test_lifespan_stops_workers_while_scheduler_sleeps(monkeypatch):
    manager = jobs.JobManager()
    monkeypatch.setattr(main, "manager", manager)
    monkeypatch.setattr(seed_demo, "seed_demo_if_needed", lambda: None)
    async with main.lifespan(main.app):
        await asyncio.sleep(0)
        assert manager._started
    assert not manager._started


@pytest.mark.asyncio
async def test_pause_joins_sibling_tasks():
    stopped = asyncio.Event()

    async def sibling():
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def pause():
        raise jobs.JobPaused()

    with pytest.raises(jobs.JobPaused):
        await utils.gather_workers(sibling(), pause())
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_pause_reaps_streaming_process(monkeypatch):
    spawn = asyncio.create_subprocess_exec
    processes = []

    async def capture(*args, **kwargs):
        proc = await spawn(*args, **kwargs)
        processes.append(proc)
        return proc

    def pause(_line):
        raise jobs.JobPaused()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    with pytest.raises(jobs.JobPaused):
        await downloader._run_streaming(
            [sys.executable, "-uc", "import time; print('started'); time.sleep(5)"], pause
        )
    assert processes[0].returncode is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("status,span", [(200, ""), (206, "bytes 2-3/4"), (206, "bytes 0-1/5")])
async def test_reject_incorrect_ranges(tmp_path, status, span):
    def respond(_request):
        return httpx.Response(status, headers={"Content-Range": span}, content=b"ab")

    dest = tmp_path / "chunk"
    dest.write_bytes(b"1234")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(parallel.ParallelError) as error:
            await parallel._fetch_chunk(client, "https://example.invalid", {}, dest, 0, 1, 0)
    assert error.value.unsupported
    assert dest.read_bytes() == b"1234"


def test_library_uses_two_queries_and_keeps_latest_job_per_video(monkeypatch):
    now = utils.now_iso()
    for vid in ("one", "two", "three"):
        db.execute("INSERT INTO videos(video_id,title,url,created_at,updated_at) VALUES(?,?,?,?,?)",
                   (vid, vid, "test", now, now))
        for status in ("failed", "done"):
            db.execute("INSERT INTO jobs(video_id,type,status,created_at) VALUES(?,'download',?,?)",
                       (vid, status, now))
    query = db.query_all
    calls = []

    def counted(sql, *args):
        calls.append(sql)
        return query(sql, *args)

    monkeypatch.setattr(db, "query_all", counted)
    videos = presenters.list_videos()
    assert len(videos) == 3
    assert len(calls) == 2
    for video in videos:
        job = video["latest_jobs"]["download"]
        assert job["video_id"] == video["video_id"]
        assert job["status"] == "done"


@pytest.mark.asyncio
async def test_restart_keeps_committed_source(monkeypatch, tmp_path):
    from app import pipeline

    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path)
    source = tmp_path / "saved" / "source" / "video.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"original")
    now = utils.now_iso()
    db.execute("INSERT INTO videos(video_id,title,url,source_video,created_at,updated_at) VALUES(?,?,?,?,?,?)",
               ("saved", "test", "test", "source/video.mp4", now, now))
    monkeypatch.setattr(pipeline, "download_video", lambda *_a, **_kw: pytest.fail("redownload"))
    await pipeline.execute_download({"video_id": "saved"}, lambda *_: None)
    assert source.read_bytes() == b"original"


@pytest.mark.asyncio
async def test_kb_pause_and_resume_sync_status(monkeypatch):
    manager = jobs.JobManager()
    monkeypatch.setattr(main, "manager", manager)
    monkeypatch.setattr(main, "is_llm_configured", lambda _: True)
    kb = main.knowledge.create_kb("暂停测试", ["test"], "")
    jid = (await main._enqueue_kb_build(kb["id"]))["job_id"]
    assert manager.request_pause(jid)["ok"]
    assert main.knowledge.get_kb(kb["id"])["status"] == "paused"
    with pytest.raises(main.HTTPException) as error:
        await main._enqueue_kb_build(kb["id"])
    assert error.value.status_code == 409
    assert (await manager.resume(jid))["ok"]
    assert main.knowledge.get_kb(kb["id"])["status"] == "queued"
