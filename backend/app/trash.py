"""Reversible, same-volume moves. SQLite records intent before touching files."""
from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from contextlib import suppress
from pathlib import Path

from . import config, db
from .utils import json_dumps, now_iso


class TrashError(Exception):
    pass


def _folder(token: str) -> Path:
    # Only use tokens read from the database.
    return config.DATA_DIR / "trash" / uuid.UUID(token).hex


def _paths(vid: str) -> dict[str, Path]:
    if not vid or Path(vid).name != vid or vid in (".", ".."):
        raise TrashError("视频目录无效。")
    return {
        "library": config.LIBRARY_DIR / vid,
        **{kind: config.EXPORTS_DIR / f"{vid}_{kind}_bundle.zip" for kind in ("film", "source")},
    }


def _move(row: sqlite3.Row, to_trash: bool, *, rollback: bool = False) -> None:
    folder = _folder(row["token"])
    if to_trash:
        folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink() or folder.parent.is_symlink():
        raise TrashError("回收站目录不能是符号链接。")
    paths = _paths(row["video_id"])
    for name in json.loads(row["payload"])["files"]:
        src, dst = paths[name], folder / name
        if not to_trash:
            src, dst = dst, src
        if src.is_symlink() or dst.is_symlink():
            raise TrashError("发现符号链接，已停止移动。")
        if rollback and dst.exists() and not src.exists():
            continue
        if dst.exists() or not src.exists():
            raise TrashError("文件缺失或目标已存在，未覆盖现有文件。")
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)


def _rollback(row: sqlite3.Row) -> None:
    deleting = row["state"] == "moving"
    _move(row, not deleting, rollback=True)
    if deleting:
        with suppress(FileNotFoundError):
            _folder(row["token"]).rmdir()
        db.execute("DELETE FROM video_trash WHERE token=?", (row["token"],))
    else:
        db.execute("UPDATE video_trash SET state='stored' WHERE token=?", (row["token"],))


def recover() -> None:
    """Interrupted delete/restore transactions never committed their DB changes."""
    for row in db.query_all("SELECT * FROM video_trash WHERE state IN ('moving','restoring')"):
        try:
            _rollback(row)
        except (OSError, TrashError):
            # Keep the journal visible for a manual retry.
            continue


def entries() -> list[dict]:
    return [dict(r) for r in db.query_all(
        "SELECT token,video_id,title,deleted_at,state FROM video_trash ORDER BY deleted_at DESC, rowid DESC"
    )]


def _entry(token: str) -> sqlite3.Row:
    row = db.query_one("SELECT * FROM video_trash WHERE token=?", (token,))
    if not row:
        raise TrashError("未找到回收站记录。")
    return row


def discard(vid: str) -> str:
    token = uuid.uuid4().hex
    paths = _paths(vid)
    if any(path.is_symlink() for path in paths.values()):
        raise TrashError("不移动符号链接，请检查素材目录。")
    with db.connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        video = conn.execute("SELECT * FROM videos WHERE video_id=?", (vid,)).fetchone()
        if not video:
            raise TrashError("视频不存在。")
        if conn.execute("SELECT 1 FROM video_trash WHERE video_id=? AND state IN ('moving','restoring')", (vid,)).fetchone():
            raise TrashError("请先在回收站重试未完成的移动。")
        if conn.execute("SELECT 1 FROM jobs WHERE video_id=? AND status IN ('queued','running')", (vid,)).fetchone():
            raise TrashError("仍有任务在执行，请等待完成后再删除。")
        payload = {
            "videos": [dict(video)],
            "jobs": [dict(r) for r in conn.execute("SELECT * FROM jobs WHERE video_id=?", (vid,))],
            "candidates": [dict(r) for r in conn.execute(
                "SELECT * FROM candidates WHERE video_id=? AND status='confirmed'", (vid,)
            )],
            "files": [k for k, p in paths.items() if p.exists() or p.is_symlink()],
        }
        conn.execute("INSERT INTO video_trash VALUES(?,?,?,?,'moving',?)",
                     (token, vid, video["title"], now_iso(), json_dumps(payload)))
    row = _entry(token)
    try:
        _move(row, True)
        with db.connection() as conn:
            conn.execute("DELETE FROM jobs WHERE video_id=?", (vid,))
            conn.execute("DELETE FROM candidates WHERE video_id=? AND status='confirmed'", (vid,))
            conn.execute("DELETE FROM videos WHERE id=?", (video["id"],))
            conn.execute("UPDATE video_trash SET state='stored' WHERE token=?", (token,))
    except BaseException:
        _rollback(row)
        raise
    return token


def restore(token: str) -> None:
    row = _entry(token)
    if row["state"] in ("moving", "restoring"):
        _rollback(row)
        return
    if row["state"] != "stored":
        raise TrashError("此项已开始永久清理，只能重试清理。")
    vid = row["video_id"]
    if db.query_one("SELECT 1 FROM videos WHERE video_id=?", (vid,)):
        raise TrashError("视频库已有同一视频，为避免覆盖，请先处理现有视频。")
    data = json.loads(row["payload"])
    paths = _paths(vid)
    for key in data["files"]:
        if paths[key].exists() or paths[key].is_symlink() or not (_folder(token) / key).exists():
            raise TrashError("文件缺失或目标路径已存在，未覆盖现有文件。")
    db.execute("UPDATE video_trash SET state='restoring' WHERE token=?", (token,))
    row = _entry(token)
    try:
        _move(row, False)
        with db.connection() as conn:
            for table in ("videos", "jobs", "candidates"):
                columns = {c[1] for c in conn.execute(f"PRAGMA table_info({table})")}
                for item in data[table]:
                    if item.get("topic_id") and not conn.execute(
                        "SELECT 1 FROM topics WHERE id=?", (item["topic_id"],)
                    ).fetchone():
                        if table == "candidates":
                            continue
                        item["topic_id"] = None
                    keys = [k for k in item if k in columns]
                    verb = "INSERT OR IGNORE" if table == "candidates" else "INSERT"
                    conn.execute(
                        f"{verb} INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
                        [item[k] for k in keys],
                    )
            conn.execute("DELETE FROM video_trash WHERE token=?", (token,))
    except BaseException:
        _rollback(row)
        raise
    # The database commit has completed. An empty directory is harmless.
    with suppress(OSError):
        _folder(token).rmdir()


def purge(token: str) -> None:
    row = _entry(token)
    if row["state"] not in ("stored", "purging"):
        raise TrashError("请先完成回收站修复。")
    folder = _folder(token)
    if folder.is_symlink() or folder.parent.is_symlink():
        raise TrashError("回收站路径无效。")
    db.execute("UPDATE video_trash SET state='purging' WHERE token=?", (token,))
    if folder.exists():
        shutil.rmtree(folder)
    with db.connection() as conn:
        owner = json.loads(row["payload"])["videos"][0]["id"]
        conn.execute("DELETE FROM subtitle_versions WHERE owner=?", (owner,))
        conn.execute("DELETE FROM video_trash WHERE token=?", (token,))
