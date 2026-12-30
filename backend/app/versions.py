"""Compressed subtitle snapshots scoped to a library row, never to a shared video URL."""
from __future__ import annotations

import json
import uuid
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config, db
from .utils import atomic_write_text, json_dumps, now_iso

TRANSLATION = ("zh-Hans.srt", "zh-Hans.ass", "zh-Hans.vtt", "translation_meta.json",
               "review.json", "review_report.md")
FIELDS = ("source_subtitle", "source_lang", "source_subtitle_kind", "translated_srt",
          "translated_ass", "review_json", "embedded_video", "status", "error")


def _path(lib: Path, rel: str) -> Path:
    path = lib / rel
    if lib.is_symlink() or path.is_symlink() or not path.resolve().is_relative_to(lib.resolve()):
        raise ValueError("字幕文件路径无效。")
    return path


def _snapshot(video: dict[str, Any], extra: tuple[str, ...] = ()) -> dict:
    lib = config.LIBRARY_DIR / video["video_id"]
    names = {f"translation/{name}" for name in TRANSLATION}
    if source := video.get("source_subtitle"):
        names.add(source)
        if video.get("source_subtitle_kind") in ("ocr", "asr", "embedded", "fusion"):
            names.add(str(Path(source).with_name("extract_meta.json")))
    files = {}
    for rel in names.union(extra):
        path = _path(lib, rel)
        files[rel] = path.read_text(encoding="utf-8") if path.is_file() else None
    return {"fields": {k: video.get(k) for k in FIELDS}, "manifest": video.get("manifest") or {}, "files": files}


def _apply(vid: str, snapshot: dict, *, rollback: bool) -> None:
    lib = config.LIBRARY_DIR / vid
    meta = snapshot["manifest"]
    fields = snapshot["fields"]
    for rel, text in snapshot["files"].items():
        path = _path(lib, rel)
        if text is not None:
            atomic_write_text(path, text)
        elif rollback or rel.startswith("translation/"):
            path.unlink(missing_ok=True)
    if not rollback:
        # A saved movie path may have been reused for a later encode.
        meta.update(embedded_stale=bool(meta.get("embedded_stale") or fields["embedded_video"]),
                    embedded_video=None, burned_at=None, burn_checks=None, subtitle_revision=uuid.uuid4().hex)
        fields.update(embedded_video=None, error=None)
        fields["status"] = ("reviewed" if fields["review_json"] else "translated"
                            if fields["translated_srt"] else "downloaded")
    atomic_write_text(lib / "manifest.json", json.dumps(meta, ensure_ascii=False, indent=2))
    assignments = ", ".join(f"{key}=?" for key in FIELDS)
    db.execute(f"UPDATE videos SET {assignments}, manifest_json=?, updated_at=? WHERE video_id=?",
               (*[fields[k] for k in FIELDS], json_dumps(meta), now_iso(), vid))


@contextmanager
def change(video: dict, reason: str, extra: tuple[str, ...] = ()) -> Iterator[None]:
    """Commit the previous version before overwriting anything. Restore it on I/O failure."""
    snap = _snapshot(video)
    if any(snap["files"].values()) and (video.get("translated_srt") or extra):
        db.execute("INSERT INTO subtitle_versions(owner,reason,created_at,snapshot) VALUES(?,?,?,?)",
                   (video["id"], reason, now_iso(), zlib.compress(json_dumps(snap).encode(), 1)))
    for rel in extra:
        if rel not in snap["files"]:
            path = _path(config.LIBRARY_DIR / video["video_id"], rel)
            snap["files"][rel] = path.read_text(encoding="utf-8") if path.is_file() else None
    try:
        yield
    except BaseException:
        _apply(video["video_id"], snap, rollback=True)
        raise


def history(owner: int) -> list[dict]:
    return [dict(row) for row in db.query_all(
        "SELECT id,reason,created_at FROM subtitle_versions WHERE owner=? ORDER BY id DESC", (owner,)
    )]


def restore(video: dict, revision: int) -> None:
    row = db.query_one("SELECT snapshot FROM subtitle_versions WHERE owner=? AND id=?", (video["id"], revision))
    if not row:
        raise ValueError("未找到该视频的字幕版本。")
    snap = json.loads(zlib.decompress(row["snapshot"]))
    if video.get("embedded_video") or video["manifest"].get("embedded_stale"):
        snap["manifest"]["embedded_stale"] = True
    with change(video, "恢复历史版本前", tuple(snap["files"])):
        _apply(video["video_id"], snap, rollback=False)


def invalidate(video: dict, *, review: bool = True) -> dict:
    """Detach obsolete outputs. Old reports remain in history, movies stay on disk."""
    meta = video.get("manifest") or {}
    patch = {"subtitle_revision": uuid.uuid4().hex, "embedded_video": None,
             "burn_checks": None, "burned_at": None,
             "embedded_stale": bool(video.get("embedded_video") or meta.get("embedded_stale"))}
    if review:
        tdir = config.LIBRARY_DIR / video["video_id"] / "translation"
        stale = bool(meta.get("review_stale") or video.get("review_json") or (tdir / "review.json").exists())
        for name in ("review.json", "review_report.md"):
            (tdir / name).unlink(missing_ok=True)
        patch.update(review_stale=stale, reviewed_at=None, review_score=None, review_model=None, review_passed=None)
    else:
        patch["review_stale"] = False
    return patch
