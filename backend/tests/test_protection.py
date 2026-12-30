"""Video ownership, revision history and reversible deletion. All files are synthetic."""
import asyncio
import json
import zipfile
from pathlib import Path

import pytest

from app import config, db, exporter, extractor, jobs, main, pipeline, presenters, trash, versions
from app.schemas import SubtitleEditIn
from app.subtitle import Cue, cues_to_srt
from app.utils import now_iso

VID = "testhistory"
SOURCE = "source/subtitles/ocr/video.en.srt"
SRT = "translation/zh-Hans.srt"
MOVIE = "output/test.mp4"


@pytest.fixture
def library(tmp_path, monkeypatch):
    for attr, name in (("DATA_DIR", ""), ("DB_PATH", "data.db"), ("LIBRARY_DIR", "library"),
                       ("EXPORTS_DIR", "exports"), ("WORK_DIR", "work"), ("MODELS_DIR", "models")):
        monkeypatch.setattr(config, attr, tmp_path / name)
    db.init_db()
    monkeypatch.setattr(main, "manager", jobs.JobManager())
    monkeypatch.setattr(pipeline, "_probe_dims", lambda _: (1280, 720))
    lib = config.LIBRARY_DIR / VID
    for name, text in {
        "source/video.mp4": "source", SOURCE: cues_to_srt([Cue(1, 0, 1000, "one")]),
        "source/subtitles/ocr/extract_meta.json": '{"language":"en"}',
        SRT: cues_to_srt([Cue(1, 0, 1000, "手工译文")]),
        "translation/zh-Hans.ass": "ass", "translation/zh-Hans.vtt": "vtt",
        "translation/review.json": '{"overall_score":97}', "translation/review_report.md": "review",
        "translation/notes.txt": "notes", "output/keep.mov": "keep", MOVIE: "movie",
        "source/subtitles/ocr/notes.txt": "notes",
    }.items():
        path = lib / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    now = now_iso()
    db.execute("""INSERT INTO videos(video_id,title,url,status,source_video,source_subtitle,source_subtitle_kind,
               source_lang,translated_srt,translated_ass,review_json,embedded_video,manifest_json,created_at,updated_at)
               VALUES(?,?,?,'ready','source/video.mp4',?,'ocr','en',?,'translation/zh-Hans.ass',?,?,?, ?,?)""",
               (VID, "测试", "local", SOURCE, SRT, '{"overall_score":97}', MOVIE,
                json.dumps({"embedded_video": MOVIE}), now, now))
    return lib


@pytest.mark.asyncio
async def test_edit_detaches_reports_and_film_and_restore_is_reversible(library):
    await main.edit_subtitle(VID, SubtitleEditIn(index=1, text="新译文"))
    video = presenters.get_video_detail(VID)
    assert video["phase"] == "translated" and video["review"] is None
    assert video["manifest"]["review_stale"] and video["manifest"]["embedded_stale"]
    assert video["embedded_url"] is None and (library / MOVIE).read_text() == "movie"
    with pytest.raises(exporter.ExportError, match="重新生成"):
        exporter.export_bundle(VID, True)
    with zipfile.ZipFile(exporter.export_bundle(VID, False)[0]) as zf:
        assert not any("/review/" in name for name in zf.namelist())
        assert "新译文" in zf.read(next(n for n in zf.namelist() if n.endswith("zh-Hans.srt"))).decode()
    revision = (await main.list_versions(VID))["items"][0]["id"]
    await main.restore_version(VID, revision)
    assert "手工译文" in (library / SRT).read_text()
    assert presenters.get_video_detail(VID)["review_summary"]["overall_score"] == 97
    assert not presenters.get_video_detail(VID)["has_embedded"]
    await main.restore_version(VID, (await main.list_versions(VID))["items"][0]["id"])
    assert "新译文" in (library / SRT).read_text()


def test_reextract_preserves_user_files_and_original_source(library):
    video = pipeline._video(VID)
    extractor._save_extraction(VID, library, video, "ocr", "en", [Cue(1, 0, 1000, "replacement")], {})
    assert not (library / SRT).exists()
    assert "replacement" in (library / SOURCE).read_text()
    for path in ("translation/notes.txt", "output/keep.mov", "source/subtitles/ocr/notes.txt", MOVIE):
        assert (library / path).exists()
    versions.restore(pipeline._video(VID), versions.history(video["id"])[0]["id"])
    assert "one" in (library / SOURCE).read_text() and "手工译文" in (library / SRT).read_text()


@pytest.mark.asyncio
async def test_write_failure_rolls_back(library, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(main.exporter, "update_manifest", fail)
    with pytest.raises(main.HTTPException):
        await main.edit_subtitle(VID, SubtitleEditIn(index=1, text="未完成"))
    assert "手工译文" in (library / SRT).read_text()
    assert (library / "translation/review.json").exists()
    assert presenters.get_video_detail(VID)["phase"] == "ready"


@pytest.mark.asyncio
async def test_park_conflicts_and_keep_other_videos_running(library, monkeypatch):
    manager = main.manager
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def run(jid):
        calls.append(jid)
        if len(calls) == 1:
            started.set()
            await release.wait()

    monkeypatch.setattr(manager, "_execute", run)
    first = (await manager.enqueue(VID, "extract"))["job_id"]
    second = (await manager.enqueue(VID, "review"))["job_id"]
    other = (await manager.enqueue("other", "review"))["job_id"]
    task = asyncio.create_task(manager._process(first))
    await started.wait()
    await manager._process(second)
    await manager._process(other)
    assert calls == [first, other]
    with pytest.raises(main.HTTPException):
        await main.delete_video(VID)
    release.set()
    await task
    assert manager.queues["llm"].qsize() == 3
    await manager._process(second)
    assert calls == [first, other, second]


@pytest.mark.asyncio
async def test_trash_restores_jobs_versions_exports_and_candidates(library):
    await main.edit_subtitle(VID, SubtitleEditIn(index=1, text="改后"))
    job = (await main.manager.enqueue(VID, "burn"))["job_id"]
    main.manager.request_pause(job)
    tid = db.query_one("SELECT id FROM topics LIMIT 1")[0]
    db.execute("INSERT INTO candidates(topic_id,video_id,title,url,status,discovered_at) VALUES(?,?,?,?,'confirmed',?)",
               (tid, VID, "test", "local", now_iso()))
    bundle = exporter.export_bundle(VID, False)[0]
    token = (await main.delete_video(VID))["token"]
    assert not library.exists() and not bundle.exists() and db.is_seen(VID)
    assert not db.query_one("SELECT id FROM jobs WHERE id=?", (job,))
    await main.restore_video(token)
    assert library.exists() and bundle.exists()
    assert db.query_one("SELECT status FROM jobs WHERE id=?", (job,))[0] == "paused"
    assert db.query_one("SELECT status FROM candidates WHERE video_id=?", (VID,))[0] == "confirmed"
    assert (await main.list_versions(VID))["items"]
    assert not trash.entries()


def test_failed_move_keeps_original_data(library, monkeypatch):
    bundle = exporter.export_bundle(VID, False)[0]
    rename = Path.rename

    def fail(self, dest):
        if self == bundle:
            raise PermissionError("busy")
        return rename(self, dest)

    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(PermissionError):
        trash.discard(VID)
    assert (library / SRT).exists() and bundle.exists() and pipeline._video(VID)
    assert not trash.entries()


def test_crash_recovery_and_collision(library):
    token = trash.discard(VID)
    library.mkdir()
    with pytest.raises(trash.TrashError):
        trash.restore(token)
    assert trash.entries()[0]["state"] == "stored"
    library.rmdir()
    db.execute("UPDATE video_trash SET state='restoring' WHERE token=?", (token,))
    trash._move(trash._entry(token), False)
    trash.recover()
    assert not library.exists()
    trash.restore(token)
    assert (library / SRT).exists()


@pytest.mark.asyncio
async def test_permanent_delete_requires_confirmation_and_retries(library, monkeypatch):
    await main.edit_subtitle(VID, SubtitleEditIn(index=1, text="改后"))
    owner = pipeline._video(VID)["id"]
    token = trash.discard(VID)
    with pytest.raises(main.HTTPException):
        await main.purge_video(token)
    with monkeypatch.context() as m:
        m.setattr(trash.shutil, "rmtree", lambda _: (_ for _ in ()).throw(PermissionError()))
        with pytest.raises(main.HTTPException):
            await main.purge_video(token, True)
    assert trash.entries()[0]["state"] == "purging"
    with pytest.raises(trash.TrashError):
        trash.restore(token)
    await main.purge_video(token, True)
    assert not trash.entries() and not versions.history(owner)
