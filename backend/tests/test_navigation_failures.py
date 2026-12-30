import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import config, db, jobs, knowledge, main, media, presenters, translator
from app.llm import LLMError
from app.subtitle import Cue
from app.utils import json_dumps, now_iso


@pytest.fixture(autouse=True)
def database():
    config.ensure_dirs()
    db.init_db()


def test_open_retry_never_replays_writes(monkeypatch):
    connect = sqlite3.connect
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise sqlite3.OperationalError("unable to open database file")
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", flaky)
    with db.connection() as conn:
        conn.execute("CREATE TEMP TABLE probe (id INTEGER)")
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_low_space_pauses_burn(monkeypatch):
    monkeypatch.setattr(media.shutil, "disk_usage", lambda path: SimpleNamespace(free=600 * 1024**2))

    async def burn(job, cb):
        media.check_burn_space(config.WORK_DIR)

    monkeypatch.setattr(jobs, "execute_burn", burn)
    jid = db.execute("INSERT INTO jobs(video_id,type,created_at) VALUES('space_test','burn',?)", (now_iso(),))
    try:
        await jobs.JobManager()._execute(jid)
        row = db.query_one("SELECT * FROM jobs WHERE id=?", (jid,))
        assert row["status"] == "paused" and "磁盘" in row["message"]
    finally:
        db.execute("DELETE FROM jobs WHERE id=?", (jid,))


@pytest.mark.asyncio
async def test_kb_job_target_and_delete():
    book = knowledge.create_kb("导航测试", ["测试"])
    jid = db.execute("INSERT INTO jobs(type,detail,created_at) VALUES('kb_build',?,?)",
                     (json_dumps({"kb_id": book["id"]}), now_iso()))
    try:
        assert next(j for j in presenters.list_jobs() if j["id"] == jid)["kb_name"] == "导航测试"
        with pytest.raises(HTTPException) as error:
            await main.delete_kb(book["id"])
        assert error.value.status_code == 409
        db.execute("UPDATE jobs SET status='paused' WHERE id=?", (jid,))
        await main.delete_kb(book["id"])
        assert not db.query_one("SELECT id FROM jobs WHERE id=?", (jid,))
    finally:
        db.execute("DELETE FROM jobs WHERE id=?", (jid,))
        knowledge.delete_kb(book["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, 401])
async def test_split_bad_segment_only(monkeypatch, status):
    calls = []

    async def chat(client, messages, **kwargs):
        calls.append(messages[-1]["content"])
        if len(calls) == 1:
            raise LLMError("JSON 错误", status_code=status)
        return {"summary": "测试概要"}

    monkeypatch.setattr(translator, "MAX_ANALYSIS_CHARS", 1)
    monkeypatch.setattr(translator, "chat_json", chat)
    cues = [Cue(i, i*1000, i*1000+900, f"segment{i}") for i in range(2)]
    result = translator.analyze_content(None, {}, "", cues)
    if status:
        with pytest.raises(LLMError):
            await result
        assert len(calls) == 1
    else:
        assert (await result)["summary"] == "测试概要"
        assert len(calls) == 4
        assert "segment1" not in calls[1] and "segment0" not in calls[2]


@pytest.mark.asyncio
async def test_shorter_kb_batch_after_truncation(monkeypatch):
    async def digest(*args, **kwargs):
        return {"text": "", "sources": [], "posts": 0}

    async def generate(client, messages, validator=None, **kwargs):
        if not validator:
            return {"categories": [{"name": "人物"}]}
        if "精简" not in kwargs["label"]:
            raise LLMError("too long", truncated=True)
        assert "4 条" in messages[-1]["content"]
        return validator({"entries": [{"source": "Alice", "target": "爱丽丝"}]})

    monkeypatch.setattr(knowledge, "_fetch_community_digest", digest)
    monkeypatch.setattr(knowledge, "chat_json", generate)
    book = knowledge.create_kb("恢复测试", ["访谈"])
    try:
        result = await knowledge.build_kb(SimpleNamespace(model="fake"), book["id"], refresh=False)
        assert result["added"] == 1
    finally:
        knowledge.delete_kb(book["id"])
