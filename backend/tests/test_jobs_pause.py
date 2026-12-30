"""Tests for pausing, resuming and resuming-after-restart of jobs."""
from __future__ import annotations

import asyncio

import pytest

from app import db, jobs
from app.utils import now_iso


@pytest.fixture(scope="module", autouse=True)
def _init_db():
    db.init_db()
    yield


def _new_job(status: str = "queued") -> int:
    return db.execute(
        "INSERT INTO jobs(video_id, topic_id, type, status, progress, stage, message, detail, created_at)"
        " VALUES(NULL, NULL, 'download', ?, 0, '排队中', '', '{}', ?)",
        (status, now_iso()),
    )


def _status(job_id: int) -> str:
    return db.query_one("SELECT status FROM jobs WHERE id=?", (job_id,))["status"]


def test_pause_and_resume_queued_job():
    mgr = jobs.JobManager()
    jid = _new_job()
    assert mgr.request_pause(jid)["ok"] is True
    assert _status(jid) == "paused"
    assert asyncio.run(mgr.resume(jid))["ok"] is True
    assert _status(jid) == "queued"


def test_pause_running_marks_request_and_process_pauses():
    mgr = jobs.JobManager()
    jid = _new_job("running")
    assert mgr.request_pause(jid)["status"] == "pausing"
    assert jid in mgr._pause_requested


def test_recover_on_startup_requeues_interrupted_jobs():
    jid = _new_job("running")
    mgr = jobs.JobManager()
    pending = mgr.recover_on_startup()
    assert any(p[0] == jid for p in pending)
    assert _status(jid) == "queued"


def test_ocr_does_not_wrap_job_paused_as_failure(monkeypatch):
    from pathlib import Path

    from app import ocr

    monkeypatch.setattr(ocr, "ocr_available", lambda: (True, "Vision"))
    monkeypatch.setattr(
        ocr, "probe_media",
        lambda _path: {"duration": 2.0, "width": 640, "height": 360, "video_codec": "h264"},
    )
    monkeypatch.setattr(ocr.config, "ffmpeg_decode_bin", lambda *_args: "ffmpeg")

    def pause_segment(*_args):
        raise jobs.JobPaused()

    monkeypatch.setattr(ocr, "_ocr_segment", pause_segment)
    with pytest.raises(jobs.JobPaused):
        ocr.extract_hardcoded_subtitles(
            Path("unused.mp4"),
            {"extract": {"ocr_interval": 0.5, "ocr_min_confidence": 0.4, "ocr_region": "bottom"}},
        )
