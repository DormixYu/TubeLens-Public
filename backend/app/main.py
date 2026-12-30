"""FastAPI application: API, scheduler, static media and frontend hosting."""
from __future__ import annotations

import asyncio
import json
import platform
import re
import sqlite3
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, config, cookies, db, discovery, exporter, extractor, knowledge, links, presenters, subscriptions, titles, trash, versions
from .jobs import manager
from .google_auth import GoogleError, google
from .llm import LLMClient, LLMError, chat_json, test_llm_connection
from .schemas import (
    ConfirmIn,
    CookiesBrowserIn,
    CookiesPasteIn,
    ExtractIn,
    KbBuildIn,
    KbEntryIn,
    KbIn,
    LinkBatchIn,
    LinkIn,
    RejectIn,
    SubtitleEditIn,
    TitlesTranslateIn,
    ScanIn,
    SettingsIn,
    SubscriptionPatchIn,
    SubscriptionSyncIn,
    TopicIn,
    TopicParseIn,
    TopicUnderstandIn,
    TranslateIn,
    YouTubeSearchIn,
)
from .settings_store import (
    cookies_configured,
    get_settings,
    is_llm_configured,
    update_settings,
)
from .subtitle import cues_to_vtt, minimize_punctuation, parse_subtitle_file
from .utils import atomic_write_text, json_dumps, now_iso, parse_iso

config.ensure_dirs()


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    db.init_db()
    trash.recover()
    if not google.connected:
        db.execute("DELETE FROM google_channels")
    else:
        db.execute("DELETE FROM google_channels WHERE datetime(synced_at) < datetime('now','-30 days')")
    from .seed_demo import seed_demo_if_needed

    seed_demo_if_needed()
    await manager.start()
    sched = asyncio.create_task(scheduler_loop(), name="tubelens-scheduler")
    try:
        yield
    finally:
        google.cancel()
        sched.cancel()
        await asyncio.gather(sched, return_exceptions=True)
        await manager.stop()


app = FastAPI(title="TubeLens 译制工作台", version=__version__, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:8787", "http://127.0.0.1:8787"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if config.LIBRARY_DIR.exists():
    app.mount("/media", StaticFiles(directory=str(config.LIBRARY_DIR)), name="media")

_scan_locks: dict[int, asyncio.Lock] = {}


def _lock_for(topic_id: int) -> asyncio.Lock:
    if topic_id not in _scan_locks:
        _scan_locks[topic_id] = asyncio.Lock()
    return _scan_locks[topic_id]


async def scan_topic_locked(
    topic_id: int,
    settings: dict[str, Any] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    lock = _lock_for(topic_id)
    async with lock:
        return await discovery.scan_topic(topic_id, settings, max_new=limit)


async def scheduler_loop() -> None:
    """Automatically scan due topics while the server is running."""
    await asyncio.sleep(8)
    while True:
        try:
            settings = get_settings(include_secret=True)
            if settings.get("discovery", {}).get("scheduler_enabled", True):
                rows = db.query_all("SELECT * FROM topics WHERE enabled=1 AND auto_scan=1 ORDER BY id")
                for r in rows:
                    last = parse_iso(r["last_scan_at"])
                    interval = max(15, int(r["scan_interval_minutes"] or 360)) * 60
                    if last is not None:
                        from datetime import datetime, timezone

                        elapsed = (datetime.now(timezone.utc) - last).total_seconds()
                        if elapsed < interval:
                            continue
                    try:
                        await scan_topic_locked(r["id"], settings)
                    except Exception:
                        pass
                    await asyncio.sleep(2)
                # Periodic incremental knowledge-base refresh (adds new entries, keeps edits).
                tr = settings.get("translation", {}) or {}
                if tr.get("kb_auto_update", True) and is_llm_configured(settings):
                    from datetime import datetime, timezone

                    days = max(1, int(tr.get("kb_update_days") or 30))
                    for kb in db.query_all("SELECT id, built_at, updated_at FROM knowledge_bases WHERE status='ready'"):
                        last = parse_iso(kb["built_at"] or kb["updated_at"])
                        if last is None or (datetime.now(timezone.utc) - last).days < days:
                            continue
                        try:
                            await _enqueue_kb_build(kb["id"], refresh=True)
                        except Exception:
                            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(60)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _http_error(status: int, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


def _video_row(video_id: str):
    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        raise _http_error(404, "视频不存在。")
    return row


def _video_file_exists(video_id: str, rel: str | None) -> bool:
    return bool(rel) and (config.LIBRARY_DIR / video_id / rel).exists()


async def _enqueue_download(video_id: str, topic_id: int | None = None) -> dict[str, Any]:
    row = _video_row(video_id)
    video = db.video_to_dict(row)
    if video.get("source_video") and _video_file_exists(video_id, video["source_video"]):
        raise _http_error(400, "该视频的原始素材已经下载完成。")
    db.execute("UPDATE videos SET error=NULL, updated_at=? WHERE video_id=?", (now_iso(), video_id))
    return await manager.enqueue(video_id, "download", topic_id=topic_id or video.get("topic_id"), detail={"auto": False})


async def _enqueue_translate(video_id: str, chain_review: bool = True) -> dict[str, Any]:
    row = _video_row(video_id)
    video = db.video_to_dict(row)
    settings = get_settings(include_secret=True)
    if not is_llm_configured(settings):
        raise _http_error(400, "尚未配置翻译模型：请先到「设置 → 翻译模型」填写 Base URL、模型名称与 API Key。")
    if not video.get("source_subtitle") or not _video_file_exists(video_id, video["source_subtitle"]):
        raise _http_error(400, "该视频没有可用的源字幕，无法翻译。请先发起字幕识别（语音识别 / 画面字幕 / 内嵌字幕），或配置 Cookies 后重新下载。")
    db.execute("UPDATE videos SET error=NULL, updated_at=? WHERE video_id=?", (now_iso(), video_id))
    return await manager.enqueue(
        video_id, "translate", topic_id=video.get("topic_id"),
        detail={"chain_review": chain_review, "chain_burn": bool(settings["pipeline"].get("auto_burn", False))},
    )


async def _enqueue_extract(video_id: str, method: str = "auto", chain_review: bool = True) -> dict[str, Any]:
    row = _video_row(video_id)
    video = db.video_to_dict(row)
    if not video.get("source_video") or not _video_file_exists(video_id, video["source_video"]):
        raise _http_error(400, "还没有下载原视频，无法识别字幕。")
    method = (method or "auto").strip().lower()
    if method not in ("auto", "embedded", "ocr", "asr", "fusion"):
        raise _http_error(400, "未知的字幕识别方式。")
    settings = get_settings(include_secret=True)
    caps = extractor.extraction_capabilities(settings)
    labels = {"fusion": "画面和语音融合", "embedded": "内嵌软字幕", "ocr": "画面字幕识别", "asr": "语音识别"}
    if method == "auto":
        if not caps["any"]:
            raise _http_error(400, "没有可用的字幕识别方式：请到「设置 → 字幕识别」开启画面字幕 OCR 或语音识别。")
    elif not caps.get(method):
        if method == "ocr":
            raise _http_error(400, "画面字幕识别不可用：当前环境缺少 macOS Vision 框架，或已在设置中关闭。")
        if method == "asr":
            raise _http_error(400, "语音识别不可用：未安装本地 faster-whisper，也没有配置语音识别 API。请到「设置 → 字幕识别」配置。")
        raise _http_error(400, f"{labels.get(method, method)}不可用：已在设置中关闭。")
    db.execute("UPDATE videos SET error=NULL, updated_at=? WHERE video_id=?", (now_iso(), video_id))
    return await manager.enqueue(
        video_id, "extract", topic_id=video.get("topic_id"),
        detail={
            "method": method,
            "chain_translate": True,
            "chain_review": chain_review,
            "chain_burn": bool(settings["pipeline"].get("auto_burn", False)),
        },
    )


async def _enqueue_kb_build(kb_id: int, refresh: bool = False, focus: str = "") -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    if not is_llm_configured(settings):
        raise _http_error(400, "尚未配置翻译模型：请先到「设置 → 翻译模型」完成配置，再让 TubeLens 自动搭建知识库。")
    for row in db.query_all("SELECT id, detail, status FROM jobs WHERE type='kb_build' AND status IN ('queued','running','paused')"):
        det = json.loads(row["detail"] or "{}")
        if int(det.get("kb_id") or 0) == kb_id:
            if row["status"] == "paused":
                raise _http_error(409, "搭建已暂停，请在任务中心继续。")
            return {"job_id": row["id"], "already_active": True}
    db.execute("UPDATE knowledge_bases SET status='queued', updated_at=? WHERE id=?", (now_iso(), kb_id))
    return await manager.enqueue(
        None, "kb_build", detail={"kb_id": kb_id, "refresh": bool(refresh), "focus": (focus or "").strip()[:600]}
    )


async def _enqueue_review(video_id: str) -> dict[str, Any]:
    row = _video_row(video_id)
    video = db.video_to_dict(row)
    settings = get_settings(include_secret=True)
    if not is_llm_configured(settings):
        raise _http_error(400, "尚未配置翻译模型：请先到「设置 → 翻译模型」完成配置。")
    if not video.get("translated_srt") or not _video_file_exists(video_id, video["translated_srt"]):
        raise _http_error(400, "还没有简体中文译文，请先完成翻译。")
    if not video.get("source_subtitle") or not _video_file_exists(video_id, video["source_subtitle"]):
        raise _http_error(400, "缺少源字幕，无法审校。")
    db.execute("UPDATE videos SET error=NULL, updated_at=? WHERE video_id=?", (now_iso(), video_id))
    return await manager.enqueue(
        video_id, "review", topic_id=video.get("topic_id"),
        detail={"chain_burn": bool(settings["pipeline"].get("auto_burn", False))},
    )


async def _enqueue_burn(video_id: str) -> dict[str, Any]:
    row = _video_row(video_id)
    video = db.video_to_dict(row)
    if not video.get("source_video") or not _video_file_exists(video_id, video["source_video"]):
        raise _http_error(400, "找不到原视频，无法内嵌字幕。")
    if not video.get("translated_ass") or not _video_file_exists(video_id, video["translated_ass"]):
        raise _http_error(400, "还没有简体中文字幕，请先完成翻译。")
    db.execute("UPDATE videos SET error=NULL, updated_at=? WHERE video_id=?", (now_iso(), video_id))
    return await manager.enqueue(video_id, "burn", topic_id=video.get("topic_id"), detail={})


# ---------------------------------------------------------------------------
# System / stats
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "service": "tubelens", "version": __version__, "time": now_iso()}


@app.get("/api/system")
async def system_info() -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    font_file, font_family = config.get_font()
    ffprobe = config.get_ffprobe_bin()
    caps = extractor.extraction_capabilities(settings)
    kb_count = db.query_one("SELECT COUNT(*) AS n FROM knowledge_bases")
    kb_entries = db.query_one("SELECT COUNT(*) AS n FROM kb_entries")
    return {
        "version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "yt_dlp": {"version": config.ytdlp_version(), "ok": True},
        "ffmpeg": {
            "path": config.get_ffmpeg_bin(),
            "version": config.ffmpeg_version(),
            "libass": config.ffmpeg_has_libass(),
        },
        "ffprobe": {"path": ffprobe, "ok": bool(ffprobe)},
        "font": {
            "path": str(font_file) if font_file else None,
            "family": font_family,
            "bundled": config.font_source() == "bundled-noto",
            "source": config.font_source(),
            "is_pingfang": config.is_pingfang(font_file, font_family),
        },
        "extract": {
            "embedded": caps["embedded"],
            "ocr": caps["ocr"],
            "fusion": caps.get("fusion", False),
            "ocr_engine": caps["ocr_engine"],
            "asr": caps["asr"],
            "asr_local": caps["asr_local"],
            "asr_api": caps["asr_api"],
            "any": caps["any"],
        },
        "knowledge_bases": int(kb_count["n"]) if kb_count else 0,
        "kb_entries": int(kb_entries["n"]) if kb_entries else 0,
        "data_dir": str(config.DATA_DIR),
        "db_path": str(config.DB_PATH),
        "frontend_built": (config.FRONTEND_DIST / "index.html").exists(),
        "llm_configured": is_llm_configured(settings),
        "cookies_configured": cookies_configured(settings),
        "scheduler_enabled": bool(settings["discovery"].get("scheduler_enabled", True)),
    }


@app.get("/api/stats")
async def stats() -> dict[str, Any]:
    return presenters.get_stats()


# ---------------------------------------------------------------------------
# Topics & discovery
# ---------------------------------------------------------------------------

@app.get("/api/topics")
async def get_topics() -> dict[str, Any]:
    return {"topics": presenters.list_topics()}


@app.post("/api/topics")
async def create_topic(body: TopicIn) -> dict[str, Any]:
    if not body.keywords:
        raise _http_error(400, "请至少填写一个搜索关键词。")
    if body.max_duration <= body.min_duration:
        raise _http_error(400, "最长时长必须大于最短时长。")
    ts = now_iso()
    tid = db.execute(
        """INSERT INTO topics(name, brief, keywords, exclude_keywords, min_duration, max_duration, min_views,
           upload_within_days, max_results, sort_by, enabled, auto_scan, scan_interval_minutes, is_sample, created_at, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            body.name, body.brief.strip(), json_dumps(body.keywords), json_dumps(body.exclude_keywords),
            body.min_duration, body.max_duration, body.min_views, body.upload_within_days, body.max_results,
            body.sort_by, int(body.enabled), int(body.auto_scan), body.scan_interval_minutes, 0, ts, ts,
        ),
    )
    kb_info = None
    settings = get_settings(include_secret=True)
    if body.auto_kb and is_llm_configured(settings) and not knowledge.kb_for_topic(tid):
        # Build a knowledge base for this topic so translations follow its wording.
        kws = [body.name, *body.keywords]
        try:
            kb = knowledge.create_kb(body.name, kws, body.brief or "", topic_id=tid)
            await _enqueue_kb_build(int(kb["id"]), refresh=False, focus=(body.brief or "").strip())
            kb_info = {"id": int(kb["id"]), "status": "queued"}
        except Exception:
            kb_info = None
    for t in presenters.list_topics():
        if t["id"] == tid:
            return {"topic": t, "kb": kb_info}
    raise _http_error(500, "创建主题失败。")


@app.post("/api/topics/{topic_id}/kb")
async def build_topic_kb(topic_id: int) -> dict[str, Any]:
    """Create (or reuse) the knowledge base linked to this topic and start building it."""
    row = db.query_one("SELECT * FROM topics WHERE id=?", (topic_id,))
    if not row:
        raise _http_error(404, "主题不存在。")
    topic = db.topic_to_dict(row)
    if not is_llm_configured(get_settings(include_secret=True)):
        raise _http_error(400, "尚未配置翻译模型：请先到「设置 → 翻译模型」完成配置。")
    existing = knowledge.kb_for_topic(topic_id)
    if existing:
        await _enqueue_kb_build(int(existing["id"]), refresh=True, focus=(topic.get("brief") or "").strip())
        return {"kb": existing, "queued": True}
    kb = knowledge.create_kb(
        topic["name"],
        [topic["name"], *(topic.get("keywords") or [])],
        topic.get("brief") or "",
        topic_id=topic_id,
    )
    await _enqueue_kb_build(int(kb["id"]), refresh=False, focus=(topic.get("brief") or "").strip())
    return {"kb": kb, "queued": True}


@app.put("/api/topics/{topic_id}")
async def update_topic(topic_id: int, body: TopicIn) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM topics WHERE id=?", (topic_id,))
    if not row:
        raise _http_error(404, "主题不存在。")
    if not body.keywords:
        raise _http_error(400, "请至少填写一个搜索关键词。")
    if body.max_duration <= body.min_duration:
        raise _http_error(400, "最长时长必须大于最短时长。")
    db.execute(
        """UPDATE topics SET query_cursor=CASE WHEN keywords=? THEN query_cursor ELSE 0 END,
           name=?, brief=?, keywords=?, exclude_keywords=?, min_duration=?, max_duration=?,
           min_views=?, upload_within_days=?, max_results=?, sort_by=?, enabled=?, auto_scan=?,
           scan_interval_minutes=?, is_sample=0, updated_at=? WHERE id=?""",
        (
            json_dumps(body.keywords),
            body.name, body.brief.strip(), json_dumps(body.keywords), json_dumps(body.exclude_keywords),
            body.min_duration, body.max_duration, body.min_views, body.upload_within_days, body.max_results,
            body.sort_by, int(body.enabled), int(body.auto_scan), body.scan_interval_minutes, now_iso(), topic_id,
        ),
    )
    db.execute("UPDATE videos SET topic_name=? WHERE topic_id=?", (body.name, topic_id))
    for t in presenters.list_topics():
        if t["id"] == topic_id:
            return {"topic": t}
    raise _http_error(500, "更新主题失败。")


@app.delete("/api/topics/{topic_id}")
async def delete_topic(topic_id: int) -> dict[str, Any]:
    row = db.query_one("SELECT id FROM topics WHERE id=?", (topic_id,))
    if not row:
        raise _http_error(404, "主题不存在。")
    db.execute("DELETE FROM topics WHERE id=?", (topic_id,))
    return {"ok": True}


@app.post("/api/topics/{topic_id}/scan")
async def scan_topic(topic_id: int, body: ScanIn | None = Body(default=None)) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM topics WHERE id=?", (topic_id,))
    if not row:
        raise _http_error(404, "主题不存在。")
    if not row["enabled"]:
        raise _http_error(400, "该主题已停用，请先启用后再扫描。")
    try:
        return await scan_topic_locked(topic_id, limit=body.limit if body else None)
    except discovery.ScanError as exc:
        raise _http_error(502, str(exc))


@app.post("/api/topics/scan-all")
async def scan_all_topics(body: ScanIn | None = Body(default=None)) -> dict[str, Any]:
    rows = db.query_all("SELECT id, name FROM topics WHERE enabled=1 ORDER BY id")
    if not rows:
        return {"topics": [], "added": 0, "enriched": 0, "errors": [], "message": "没有已启用的主题。"}
    sem = asyncio.Semaphore(2)
    summaries: list[dict[str, Any]] = []

    async def one(r: Any) -> None:
        async with sem:
            try:
                summaries.append(await scan_topic_locked(r["id"], limit=body.limit if body else None))
            except Exception as exc:
                summaries.append({"topic_id": r["id"], "topic_name": r["name"], "added": 0, "error": str(exc)})

    await asyncio.gather(*(one(r) for r in rows))
    summaries.sort(key=lambda s: s.get("topic_id") or 0)
    return {
        "topics": summaries,
        "added": sum(s.get("added", 0) for s in summaries),
        "enriched": sum(s.get("enriched", 0) for s in summaries),
        "errors": [s for s in summaries if s.get("error")],
    }


@app.post("/api/topics/understand")
async def understand_topic(body: TopicUnderstandIn) -> dict[str, Any]:
    """Let the model read a short keyword / description and say what it thinks the user wants.

    Nothing is turned into search settings yet: the user confirms or corrects this
    understanding first, and only then the detailed filters are filled in.
    """
    settings = get_settings(include_secret=True)
    if not is_llm_configured(settings):
        raise _http_error(400, "尚未配置翻译模型：请先到「设置 → 翻译模型」完成配置。")
    client = LLMClient.from_settings(settings)
    system = (
        "你是 YouTube 内容选题助手。用户只给出一个关键词或一句很短的描述，"
        "你要先说出自己理解的方向，等用户确认，不要急着给搜索设置。只输出合法 JSON 对象。"
    )
    user = f"""【用户输入】{body.text.strip()}

请输出 JSON：
{{"name":"主题名称（简体中文，≤14 字）","summary":"一句话说明你理解用户想看什么（≤60 字）","directions":["3-5 个具体内容方向，每个 ≤12 字，例如「打歌舞台」「成员 reaction」"],"excludes":["0-3 个通常应排除的内容类型，例如「shorts 短视频」"],"questions":["0-2 个需要用户确认的疑问，每个 ≤24 字"]}}

要求：
1. 区分核心实体、内容形式和原语言。方向之间要互补，不要把同义词当作不同方向。只排除明确拒绝的内容，不要默认排除 reaction 或短视频。
2. 用户输入很短或含义模糊时，questions 给出最关键的澄清点；含义明确时 questions 可以为空数组。
3. 不要输出搜索关键词、时长、播放量等筛选设置。
4. 只输出合法 JSON。"""
    try:
        data = await chat_json(
            client, [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.3, max_tokens=700, label="主题理解",
        )
    except LLMError as exc:
        raise _http_error(400, exc.message)
    except Exception as exc:
        raise _http_error(400, f"理解失败：{exc}")
    if not isinstance(data, dict):
        raise _http_error(400, "模型返回的格式不正确，请重试。")

    def _strings(v: Any, n: int, maxlen: int = 24) -> list[str]:
        out: list[str] = []
        for item in (v if isinstance(v, list) else []):
            t = str(item).strip()[:maxlen]
            if t and t not in out:
                out.append(t)
        return out[:n]

    text = body.text.strip()
    return {
        "understanding": {
            "text": text,
            "name": str(data.get("name") or text[:14]).strip()[:20],
            "summary": str(data.get("summary") or "").strip()[:120],
            "directions": _strings(data.get("directions"), 6),
            "excludes": _strings(data.get("excludes"), 4),
            "questions": _strings(data.get("questions"), 3, 40),
        }
    }


@app.post("/api/topics/parse")
async def parse_topic(body: TopicParseIn) -> dict[str, Any]:
    """Turn a natural-language description into topic settings with the configured LLM."""
    settings = get_settings(include_secret=True)
    if not is_llm_configured(settings):
        raise _http_error(400, "尚未配置翻译模型：请先到「设置 → 翻译模型」完成配置，再使用自然语言生成主题。")
    client = LLMClient.from_settings(settings)
    system = "你是 YouTube 内容推荐助手。根据用户描述与已确认的方向，把它转成详细的搜索主题配置。只输出合法 JSON 对象。"
    confirmed = body.confirmed
    if confirmed:
        confirmed_block = (
            "【已确认的理解】" + (confirmed.summary or "（无）") + "\n"
            "【已确认的内容方向】" + ("、".join(confirmed.directions) or "（无）") + "\n"
            "【已确认的排除方向】" + ("、".join(confirmed.excludes) or "（无）") + "\n"
            "【用户补充】" + (confirmed.note.strip() or "（无）") + "\n"
        )
    else:
        confirmed_block = ""
    user = f"""【用户描述】{body.text.strip()}
{confirmed_block}
请输出 JSON：
{{"name":"主题名称（简体中文，≤14 字）","brief":"1-2 句兴趣说明，便于后续翻译与审校理解语境","keywords":["6-10 个 YouTube 搜索关键词，用最可能搜到这类视频的语言（通常是英语或原语言），每个 2-4 个词"],"exclude_keywords":["仅填明确排除的原语言标题词，可为空"],"min_minutes":3,"max_minutes":60,"min_views":0,"upload_within_days":0,"max_results":12,"sort_by":"relevance"}}

要求：
0. 已确认的方向优先：keywords 必须覆盖每一个已确认方向；用户补充里否定或指定的内容必须体现到 keywords / exclude_keywords。
1. 每条关键词能独立检索，包含主体原名和具体节目形式。第一条最精准，第二条换内容方向，第三条换成创作者本地语言，后续补不同场景。保留实体专有拼写，不要同义堆砌。取消勾选的方向不再主动扩展。排除词不要包含核心实体。
2. 时长、播放量、发布窗口只在用户描述里有暗示时填写，否则用默认值（3 / 60 / 0 / 0）。
3. upload_within_days 只能取 0、7、30、90、365。
4. sort_by 只能取 relevance 或 date；用户强调「最新 / 近期」时用 date。
5. max_results 取 8-20。
6. 只输出合法 JSON。"""
    try:
        data = await chat_json(
            client, [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.3, max_tokens=900, label="主题解析",
        )
    except LLMError as exc:
        raise _http_error(400, exc.message)
    except Exception as exc:
        raise _http_error(400, f"解析失败：{exc}")
    if not isinstance(data, dict):
        raise _http_error(400, "模型返回的格式不正确，请重试。")

    def _strings(v: Any, n: int, maxlen: int = 60) -> list[str]:
        out: list[str] = []
        for item in (v if isinstance(v, list) else []):
            t = str(item).strip()[:maxlen]
            if t and t not in out:
                out.append(t)
        return out[:n]

    def _int(v: Any, lo: int, hi: int, dflt: int) -> int:
        try:
            return max(lo, min(hi, int(float(v))))
        except Exception:
            return dflt

    text = body.text.strip()
    excludes = list(dict.fromkeys(t.strip() for t in [
        *(confirmed.excludes if confirmed else []), *_strings(data.get("exclude_keywords"), 6)
    ] if t.strip()))[:12]
    keywords = []
    seen = set()
    for kw in _strings(data.get("keywords"), 10):
        key = " ".join(kw.casefold().split())
        if key not in seen and not any(ex.casefold() in key for ex in excludes):
            keywords.append(kw)
            seen.add(key)
    if not keywords:
        raise _http_error(400, "模型没有给出可用的搜索关键词，请补充一句更具体的描述。")
    min_minutes = _int(data.get("min_minutes"), 1, 720, 3)
    max_minutes = _int(data.get("max_minutes"), 2, 1440, 60)
    if max_minutes <= min_minutes:
        max_minutes = min(1440, max(min_minutes * 2, min_minutes + 5))
    window = _int(data.get("upload_within_days"), 0, 365, 0)
    if window not in (0, 7, 30, 90, 365):
        window = min((7, 30, 90, 365), key=lambda w: abs(w - window)) if window else 0
    sort_by = str(data.get("sort_by") or "relevance").strip().lower()
    if sort_by not in ("relevance", "date"):
        sort_by = "relevance"
    return {
        "topic": {
            "name": str(data.get("name") or text[:14]).strip()[:20],
            "brief": str(data.get("brief") or text)[:300],
            "keywords": keywords,
            "exclude_keywords": excludes,
            "min_minutes": min_minutes,
            "max_minutes": max_minutes,
            "min_views": _int(data.get("min_views"), 0, 10_000_000, 0),
            "upload_within_days": window,
            "max_results": _int(data.get("max_results"), 3, 30, 12),
            "sort_by": sort_by,
        }
    }


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------

@app.get("/api/candidates")
async def get_candidates(
    status: str = Query("inbox"),
    topic_id: int | None = Query(None),
    limit: int = Query(100, ge=1, le=300),
) -> dict[str, Any]:
    where = ["c.status = ?"]
    params: list[Any] = [status]
    if topic_id:
        where.append("c.topic_id = ?")
        params.append(topic_id)
    # Filter before LIMIT so both the page and total describe the same result set.
    where.append("NOT EXISTS (SELECT 1 FROM seen_videos sv WHERE sv.video_id = c.video_id)")
    sub_topic = db.query_one("SELECT id FROM topics WHERE kind='subscriptions' ORDER BY id LIMIT 1")
    if sub_topic:
        where.append(
            f"(c.topic_id != ? OR EXISTS (SELECT 1 FROM {subscriptions.channel_table()} s "
            "WHERE s.channel_id = c.channel_id AND s.enabled = 1))"
        )
        params.append(sub_topic["id"])
    rows = db.query_all(
        f"""SELECT c.*, t.name AS topic_name FROM candidates c JOIN topics t ON t.id = c.topic_id
            WHERE {' AND '.join(where)} ORDER BY c.score DESC, c.discovered_at DESC, c.id DESC LIMIT ?""",
        (*params, limit),
    )
    total_row = db.query_one(
        f"SELECT COUNT(*) AS n FROM candidates c WHERE {' AND '.join(where)}", tuple(params)
    )
    items = []
    for r in rows:
        d = presenters.serialize_candidate(r)
        d["topic_name"] = r["topic_name"]
        items.append(d)
    total = int(total_row["n"]) if total_row else len(items)
    return {"items": items, "total": total}


# ---------------------------------------------------------------------------
# Manual link import (paste a YouTube URL)
# ---------------------------------------------------------------------------

@app.post("/api/links/expand")
async def expand_link(body: LinkIn) -> dict[str, Any]:
    """Expand a playlist link into the video links it contains."""
    if not links.is_playlist_url(body.url):
        return {"playlist": False, "urls": [body.url]}
    try:
        return await links.expand_playlist(body.url)
    except links.LinkError as exc:
        raise _http_error(400, exc.message)


@app.post("/api/links/preview")
async def preview_link(body: LinkIn) -> dict[str, Any]:
    try:
        preview = await links.preview_link(body.url)
    except links.LinkError as exc:
        raise _http_error(400, exc.message)
    return {"preview": preview}


@app.post("/api/links/import")
async def import_link(body: LinkIn) -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    try:
        preview = await links.preview_link(body.url)
        result = await links.import_link(body.url, topic_id=body.topic_id, settings=settings, preview=preview)
    except links.LinkError as exc:
        raise _http_error(400, exc.message)
    vid = result["video_id"]
    job = None
    if body.download:
        row = _video_row(vid)
        video = db.video_to_dict(row)
        if video.get("source_video") and _video_file_exists(vid, video["source_video"]):
            job = {"skipped": True, "reason": "视频库中已存在该视频的素材"}
        else:
            enq = await manager.enqueue(vid, "download", topic_id=video.get("topic_id"), detail={"auto": False})
            job = {"job_id": enq["job_id"], "already_active": enq["already_active"], "skipped": False, "lane": enq.get("lane")}
    return {"video_id": vid, "created": result["created"], "preview": result["preview"], "job": job}


@app.post("/api/links/import-batch")
async def import_links(body: LinkBatchIn) -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    results: list[dict[str, Any]] = []
    for raw in body.urls:
        url = links.find_youtube_url(raw) or raw.strip()
        try:
            preview = await links.preview_link(url, settings)
            result = await links.import_link(url, topic_id=body.topic_id, settings=settings, preview=preview)
        except links.LinkError as exc:
            results.append({"url": raw, "ok": False, "error": exc.message})
            continue
        except Exception as exc:
            results.append({"url": raw, "ok": False, "error": f"导入失败：{exc}"})
            continue
        vid = result["video_id"]
        item: dict[str, Any] = {
            "url": raw, "ok": True, "video_id": vid, "created": result["created"],
            "title": result["preview"].get("title"), "thumbnail": result["preview"].get("thumbnail"),
            "job": None, "skipped": False,
        }
        if body.download:
            row = _video_row(vid)
            video = db.video_to_dict(row)
            if video.get("source_video") and _video_file_exists(vid, video["source_video"]):
                item["skipped"] = True
            else:
                enq = await manager.enqueue(vid, "download", topic_id=video.get("topic_id"), detail={"auto": False})
                item["job"] = {"job_id": enq["job_id"], "already_active": enq["already_active"]}
        results.append(item)
    return {"results": results, "imported": sum(1 for r in results if r.get("ok"))}


@app.post("/api/candidates/confirm")
async def confirm_candidates(body: ConfirmIn) -> dict[str, Any]:
    confirmed = 0
    job_results: list[dict[str, Any]] = []
    for cid in body.candidate_ids:
        row = db.query_one(
            "SELECT c.*, t.name AS topic_name FROM candidates c JOIN topics t ON t.id=c.topic_id WHERE c.id=?",
            (cid,),
        )
        if not row:
            continue
        cand = db.candidate_to_dict(row)
        if cand["status"] != "inbox":
            continue
        vid = cand["video_id"]
        existing = db.query_one("SELECT * FROM videos WHERE video_id=?", (vid,))
        if not existing:
            ts = now_iso()
            db.execute(
                """INSERT INTO videos(video_id, topic_id, topic_name, title, channel, channel_id, duration,
                   view_count, thumbnail_url, description, upload_date, url, status, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    vid, cand["topic_id"], row["topic_name"], cand["title"], cand["channel"], cand["channel_id"],
                    cand["duration"], cand["view_count"], cand["thumbnail_url"], cand["description"],
                    cand["upload_date"], cand["url"], "queued", ts, ts,
                ),
            )
            existing = db.query_one("SELECT * FROM videos WHERE video_id=?", (vid,))
        db.execute("UPDATE candidates SET status='confirmed' WHERE id=?", (cid,))
        confirmed += 1
        video = db.video_to_dict(existing)
        if video.get("source_video") and _video_file_exists(vid, video["source_video"]):
            job_results.append({"video_id": vid, "skipped": True, "reason": "视频库中已存在该视频的素材"})
            continue
        enq = await manager.enqueue(vid, "download", topic_id=cand["topic_id"], detail={"auto": False})
        job_results.append({
            "video_id": vid, "job_id": enq["job_id"], "already_active": enq["already_active"], "skipped": False,
        })
    return {"confirmed": confirmed, "jobs": job_results}


@app.post("/api/candidates/{candidate_id}/reject")
async def reject_candidate(candidate_id: int) -> dict[str, Any]:
    n = db.execute_rowcount("UPDATE candidates SET status='rejected' WHERE id=? AND status='inbox'", (candidate_id,))
    if n == 0:
        raise _http_error(404, "候选视频不存在或已处理。")
    return {"ok": True}


@app.post("/api/candidates/reject")
async def reject_candidates(body: RejectIn) -> dict[str, Any]:
    count = 0
    for cid in body.candidate_ids:
        count += db.execute_rowcount("UPDATE candidates SET status='rejected' WHERE id=? AND status='inbox'", (cid,))
    return {"rejected": count}


# ---------------------------------------------------------------------------
# Global YouTube search (search beyond the local inbox)
# ---------------------------------------------------------------------------

def _local_google(request: Request) -> None:
    if not request.client or request.client.host not in ("127.0.0.1", "::1", "testclient"):
        raise _http_error(403, "请从本机访问 Google 授权。")
    if not re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\]|testserver)(?::\d+)?", request.headers.get("host", "")):
        raise _http_error(403, "请通过本机 TubeLens 页面操作。")
    origin = request.headers.get("origin")
    if origin and origin not in (f"http://{request.headers.get('host')}", "http://localhost:5173", "http://127.0.0.1:5173"):
        raise _http_error(403, "请通过本机 TubeLens 页面操作。")


@app.get("/api/google/status")
async def google_status(request: Request) -> dict:
    _local_google(request)
    return google.status()


@app.post("/api/google/connect")
async def google_connect(request: Request, body: dict) -> dict:
    _local_google(request)
    try:
        return {"url": await google.start(body)}
    except GoogleError as exc:
        raise _http_error(400, str(exc)) from exc
    except OSError as exc:
        raise _http_error(503, "无法启动本机授权回调，请稍后重试。") from exc


@app.delete("/api/google")
async def google_disconnect(request: Request) -> dict:
    _local_google(request)
    return {"warning": await google.disconnect()}


@app.post("/api/youtube/search")
async def search_youtube(body: YouTubeSearchIn) -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    try:
        items = await discovery.youtube_search(body.query, settings, limit=body.limit)
    except discovery.ScanError as exc:
        raise _http_error(502, str(exc))
    for item in items:
        vid = item["video_id"]
        lib = db.query_one("SELECT video_id FROM videos WHERE video_id=?", (vid,))
        cand = db.query_one("SELECT id FROM candidates WHERE video_id=? AND status='inbox' LIMIT 1", (vid,))
        item["in_library"] = bool(lib)
        item["in_inbox"] = bool(cand)
    return {"query": body.query.strip(), "items": items}


# ---------------------------------------------------------------------------
# Subscribed channels (from the signed-in YouTube account)
# ---------------------------------------------------------------------------

@app.get("/api/subscriptions")
async def get_subscriptions() -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    topic = db.query_one("SELECT * FROM topics WHERE kind='subscriptions' ORDER BY id LIMIT 1")
    return {
        "items": subscriptions.list_subscriptions(),
        "google_connected": google.connected,
        "topic": db.topic_to_dict(topic) if topic else None,
        "cookies_configured": cookies_configured(settings),
    }


@app.post("/api/subscriptions/refresh")
async def refresh_subscriptions() -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    try:
        channels = await subscriptions.fetch_subscribed_channels(settings)
    except subscriptions.SubscriptionError as exc:
        raise _http_error(400, exc.message)
    subscriptions.ensure_subscription_topic()
    return {"channels": len(channels), "items": subscriptions.list_subscriptions()}


@app.post("/api/subscriptions/sync")
async def sync_subscriptions_route(body: SubscriptionSyncIn | None = Body(default=None)) -> dict[str, Any]:
    settings = get_settings(include_secret=True)
    try:
        return await subscriptions.sync_subscriptions(
            settings,
            within_days=body.within_days if body else None,
            max_total=body.max_total if body else None,
        )
    except subscriptions.SubscriptionError as exc:
        raise _http_error(400, exc.message)


@app.patch("/api/subscriptions/{channel_id}")
async def patch_subscription(channel_id: str, body: SubscriptionPatchIn) -> dict[str, Any]:
    n = db.execute_rowcount(f"UPDATE {subscriptions.channel_table()} SET enabled=? WHERE channel_id=?", (int(body.enabled), channel_id))
    if not body.enabled:
        # A paused channel must not keep showing up in the inbox.
        sub_topic = db.query_one("SELECT id FROM topics WHERE kind='subscriptions' ORDER BY id LIMIT 1")
        if sub_topic:
            db.execute(
                "DELETE FROM candidates WHERE topic_id=? AND channel_id=? AND status='inbox'",
                (sub_topic["id"], channel_id),
            )
    if n == 0:
        raise _http_error(404, "关注的频道不存在。")
    return {"ok": True, "items": subscriptions.list_subscriptions()}


@app.delete("/api/subscriptions/{channel_id}")
async def delete_subscription(channel_id: str) -> dict[str, Any]:
    db.execute(f"DELETE FROM {subscriptions.channel_table()} WHERE channel_id=?", (channel_id,))
    return {"ok": True, "items": subscriptions.list_subscriptions()}


# ---------------------------------------------------------------------------
# Videos
# ---------------------------------------------------------------------------

@app.get("/api/videos")
async def get_videos() -> dict[str, Any]:
    return {"items": presenters.list_videos()}


@app.get("/api/videos/{video_id}")
async def get_video(video_id: str) -> dict[str, Any]:
    detail = presenters.get_video_detail(video_id)
    if not detail:
        raise _http_error(404, "视频不存在。")
    return detail


@app.get("/api/videos/{video_id}/subtitles")
async def get_video_subtitles(video_id: str) -> dict[str, Any]:
    view = presenters.subtitle_view(video_id)
    if not view:
        raise _http_error(404, "视频不存在。")
    return view


@app.post("/api/videos/{video_id}/audio-check")
async def check_audio(video_id: str) -> dict:
    from . import asr, quality
    from .media import MediaError

    _require_idle(video_id)
    video = db.video_to_dict(_video_row(video_id))
    if not video.get("source_video") or not video.get("source_subtitle"):
        raise _http_error(400, "请先下载视频和源字幕。")
    if quality.sampling.locked():
        raise _http_error(409, "另一段视频正在抽检，请稍后再试。")
    try:
        result = await quality.check(video, get_settings(include_secret=True))
    except (ValueError, asr.ASRError, MediaError) as exc:
        raise _http_error(400, str(exc))
    except Exception:
        raise _http_error(400, "本地抽检失败，请检查原片、FFmpeg 和语音模型。")
    current = db.video_to_dict(_video_row(video_id))
    if any(current.get(k) != video.get(k) for k in ("id", "source_subtitle", "updated_at")):
        raise _http_error(409, "抽检期间视频已修改，请重新抽检。")
    _require_idle(video_id)
    from .exporter import update_manifest
    update_manifest(video_id, audio_check=result)
    return result


@app.get("/api/videos/{video_id}/subtitle.vtt")
async def get_video_vtt(video_id: str) -> Response:
    row = _video_row(video_id)
    video = db.video_to_dict(row)
    lib = config.LIBRARY_DIR / video_id
    vtt_path = lib / "translation" / "zh-Hans.vtt"
    if vtt_path.exists():
        text = vtt_path.read_text(encoding="utf-8")
    elif video.get("translated_srt") and (lib / video["translated_srt"]).exists():
        cues = parse_subtitle_file(lib / video["translated_srt"], auto=False)
        text = cues_to_vtt(cues)
    else:
        raise _http_error(404, "尚无中文字幕。")
    return Response(content=text, media_type="text/vtt; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.post("/api/videos/{video_id}/download")
async def video_download(video_id: str) -> dict[str, Any]:
    return await _enqueue_download(video_id)


@app.post("/api/videos/{video_id}/extract")
async def video_extract(video_id: str, body: ExtractIn | None = Body(default=None)) -> dict[str, Any]:
    method = "auto" if body is None else body.method
    chain_review = True if body is None else body.chain_review
    return await _enqueue_extract(video_id, method=method, chain_review=chain_review)


@app.post("/api/videos/{video_id}/translate")
async def video_translate(video_id: str, body: TranslateIn | None = Body(default=None)) -> dict[str, Any]:
    chain_review = True if body is None else body.chain_review
    return await _enqueue_translate(video_id, chain_review=chain_review)


@app.post("/api/videos/{video_id}/review")
async def video_review(video_id: str) -> dict[str, Any]:
    return await _enqueue_review(video_id)


@app.post("/api/videos/{video_id}/burn")
async def video_burn(video_id: str) -> dict[str, Any]:
    return await _enqueue_burn(video_id)


@app.post("/api/videos/{video_id}/retry")
async def video_retry(video_id: str) -> dict[str, Any]:
    _video_row(video_id)
    failed = db.query_one(
        "SELECT * FROM jobs WHERE video_id=? AND status='failed' ORDER BY id DESC LIMIT 1", (video_id,)
    )
    if not failed:
        raise _http_error(400, "没有需要重试的失败任务。")
    typ = failed["type"]
    if typ == "download":
        return await _enqueue_download(video_id)
    if typ == "extract":
        failed_detail = db.job_to_dict(failed).get("detail") or {}
        return await _enqueue_extract(video_id, method=str(failed_detail.get("method") or "auto"))
    if typ == "translate":
        return await _enqueue_translate(video_id, chain_review=True)
    if typ == "review":
        return await _enqueue_review(video_id)
    if typ == "burn":
        return await _enqueue_burn(video_id)
    raise _http_error(400, "未知任务类型，无法重试。")


@app.get("/api/videos/{video_id}/export")
async def video_export(video_id: str, include_embedded: bool = Query(False)) -> FileResponse:
    _video_row(video_id)
    try:
        if manager.writing(video_id):
            raise exporter.ExportError("文件正在更新，请等待当前任务完成后再导出。")
        async with manager.reserve(video_id):
            path, name = await asyncio.to_thread(exporter.export_bundle, video_id, include_embedded)
    except exporter.ExportError as exc:
        raise _http_error(400, str(exc))
    except Exception as exc:
        raise _http_error(500, f"打包失败：{exc}")
    return FileResponse(path, media_type="application/zip", filename=name)


@app.put("/api/videos/{video_id}/subtitles")
async def edit_subtitle(video_id: str, body: SubtitleEditIn) -> dict[str, Any]:
    """Manually correct one translated cue and rewrite the SRT / ASS / VTT files."""
    from . import pipeline
    from .reviewer import render_srt_and_ass
    from .subtitle import clean_cue_text

    row = _video_row(video_id)
    _require_idle(video_id)
    video = db.video_to_dict(row)
    rel = video.get("translated_srt")
    if not rel:
        raise _http_error(400, "还没有译文可修改。")
    path = config.LIBRARY_DIR / video_id / rel
    if not path.exists():
        raise _http_error(404, "译文文件不存在。")
    cues = parse_subtitle_file(path, auto=False)
    target = next((c for c in cues if c.index == body.index), None)
    if target is None:
        raise _http_error(404, "找不到这条字幕。")
    text = minimize_punctuation(body.text.strip())
    if not clean_cue_text(text):
        raise _http_error(400, "译文不能为空，否则会导致后续字幕错位。")
    target.text = text

    settings = get_settings(include_secret=True)
    width, height = pipeline._probe_dims(video)
    out_w, out_h = pipeline._output_dims(
        width, height, (settings.get("pipeline") or {}).get("burn_quality", "original")
    )
    _, font_name = config.resolve_font(settings)
    srt, ass = render_srt_and_ass(
        cues, settings["subtitle"], font_name, out_w, out_h,
        layout=pipeline._burn_layout(video, settings),
        positions=pipeline._cue_positions(config.LIBRARY_DIR / video_id, video.get("source_subtitle")),
    )
    tdir = path.parent
    try:
        with versions.change(video, f"手动修改第 {body.index} 条前"):
            atomic_write_text(tdir / "zh-Hans.srt", srt)
            atomic_write_text(tdir / "zh-Hans.ass", ass)
            atomic_write_text(tdir / "zh-Hans.vtt", cues_to_vtt(cues))
            patch = versions.invalidate(video)
            db.execute(
                """UPDATE videos SET review_json=NULL, embedded_video=NULL, status='translated',
                   error=NULL, updated_at=? WHERE video_id=?""", (now_iso(), video_id)
            )
            exporter.update_manifest(video_id, **patch)
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise _http_error(409, f"字幕保存失败，请检查可用空间和权限。{exc}") from exc
    return {"ok": True, "index": body.index, "text": text}


def _require_idle(video_id: str) -> None:
    if manager.writing(video_id) or db.query_one(
        "SELECT 1 FROM jobs WHERE video_id=? AND status IN ('queued','running')", (video_id,)
    ):
        raise _http_error(409, "视频文件正在使用中，请等待任务完成。")


@app.get("/api/videos/{video_id}/versions")
async def list_versions(video_id: str) -> dict:
    return {"items": versions.history(_video_row(video_id)["id"])}


@app.post("/api/videos/{video_id}/versions/{revision}/restore")
async def restore_version(video_id: str, revision: int) -> dict:
    video = db.video_to_dict(_video_row(video_id))
    _require_idle(video_id)
    try:
        versions.restore(video, revision)
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise _http_error(409, f"恢复失败。{exc}") from exc
    return {"ok": True}


@app.delete("/api/videos/{video_id}")
async def delete_video(video_id: str) -> dict[str, Any]:
    _video_row(video_id)
    _require_idle(video_id)
    try:
        return {"ok": True, "token": trash.discard(video_id)}
    except (OSError, sqlite3.Error, trash.TrashError) as exc:
        raise _http_error(409, f"移入回收站失败，请检查文件或在回收站重试。{exc}") from exc


@app.get("/api/trash")
async def list_trash() -> dict:
    return {"items": trash.entries()}


@app.post("/api/trash/{token}/restore")
async def restore_video(token: str) -> dict:
    try:
        trash.restore(token)
    except (OSError, sqlite3.Error, trash.TrashError) as exc:
        raise _http_error(409, f"恢复失败。{exc}") from exc
    return {"ok": True}


@app.delete("/api/trash/{token}")
async def purge_video(token: str, confirm: bool = False) -> dict:
    if not confirm:
        raise _http_error(400, "请确认永久删除。")
    try:
        trash.purge(token)
    except (OSError, sqlite3.Error, trash.TrashError) as exc:
        raise _http_error(409, f"永久删除未完成，可重试清理。{exc}") from exc
    return {"ok": True}


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

@app.post("/api/jobs/{job_id}/pause")
async def pause_job(job_id: int) -> dict[str, Any]:
    result = manager.request_pause(job_id)
    if not result.get("ok"):
        raise _http_error(400, result.get("error") or "无法暂停任务。")
    return result


@app.post("/api/jobs/{job_id}/resume")
async def resume_job(job_id: int) -> dict[str, Any]:
    result = await manager.resume(job_id)
    if not result.get("ok"):
        raise _http_error(400, result.get("error") or "无法继续任务。")
    return result


@app.get("/api/jobs")
async def get_jobs(limit: int = Query(80, ge=1, le=300), active_only: bool = Query(False)) -> dict[str, Any]:
    items = presenters.list_jobs(limit=limit, active_only=active_only)
    active = db.query_one("SELECT COUNT(*) AS n FROM jobs WHERE status IN ('queued','running')")
    return {"items": items, "active_count": int(active["n"]) if active else 0, "lanes": manager.lane_snapshot()}


# ---------------------------------------------------------------------------
# Knowledge bases
# ---------------------------------------------------------------------------

@app.get("/api/kbs")
async def get_kbs() -> dict[str, Any]:
    return {"items": knowledge.list_kbs()}


@app.post("/api/kbs")
async def create_kb(body: KbIn) -> dict[str, Any]:
    try:
        kb = knowledge.create_kb(body.name, body.keywords, body.description)
    except knowledge.KnowledgeError as exc:
        raise _http_error(400, exc.message)
    job = None
    warning = None
    if body.auto_build:
        settings = get_settings(include_secret=True)
        if is_llm_configured(settings):
            job = await _enqueue_kb_build(kb["id"])
        else:
            warning = "知识库已创建。尚未配置翻译模型，配置后点击「自动搭建」即可生成知识体系。"
    return {"kb": knowledge.get_kb(kb["id"]), "job": job, "warning": warning}


@app.get("/api/kbs/{kb_id}")
async def get_kb(kb_id: int) -> dict[str, Any]:
    kb = knowledge.get_kb(kb_id)
    if not kb:
        raise _http_error(404, "知识库不存在。")
    return {"kb": kb}


@app.put("/api/kbs/{kb_id}")
async def update_kb(kb_id: int, body: KbIn) -> dict[str, Any]:
    try:
        kb = knowledge.update_kb(kb_id, name=body.name, keywords=body.keywords, description=body.description)
    except knowledge.KnowledgeError as exc:
        raise _http_error(404, exc.message)
    return {"kb": kb}


@app.delete("/api/kbs/{kb_id}")
async def delete_kb(kb_id: int) -> dict[str, Any]:
    rows = db.query_all("SELECT * FROM jobs WHERE type='kb_build' AND status IN ('queued','running','paused')")
    related = [row for row in rows if db.job_to_dict(row)["detail"].get("kb_id") == kb_id]
    if any(row["status"] != "paused" for row in related):
        raise _http_error(409, "知识库正在搭建，请先在任务中心暂停再删除。")
    if not knowledge.delete_kb(kb_id):
        raise _http_error(404, "知识库不存在。")
    for row in related:
        db.execute("DELETE FROM jobs WHERE id=? AND status='paused'", (row["id"],))
    return {"ok": True}


@app.post("/api/kbs/{kb_id}/build")
async def build_kb(kb_id: int, body: KbBuildIn | None = Body(default=None)) -> dict[str, Any]:
    if not knowledge.get_kb(kb_id):
        raise _http_error(404, "知识库不存在。")
    return await _enqueue_kb_build(
        kb_id,
        refresh=bool(body.refresh) if body else False,
        focus=(body.focus if body else "") or "",
    )


@app.post("/api/kbs/{kb_id}/entries")
async def add_kb_entry(kb_id: int, body: KbEntryIn) -> dict[str, Any]:
    try:
        entry = knowledge.add_entry(
            kb_id, source=body.source, target=body.target, category=body.category,
            aliases=body.aliases, note=body.note, langs=body.langs,
        )
    except knowledge.KnowledgeError as exc:
        raise _http_error(400, exc.message)
    return {"entry": entry}


@app.put("/api/kbs/{kb_id}/entries/{entry_id}")
async def update_kb_entry(kb_id: int, entry_id: int, body: KbEntryIn) -> dict[str, Any]:
    try:
        entry = knowledge.update_entry(
            kb_id, entry_id, source=body.source, target=body.target, category=body.category,
            aliases=body.aliases, note=body.note, langs=body.langs,
        )
    except knowledge.KnowledgeError as exc:
        raise _http_error(404, exc.message)
    return {"entry": entry}


@app.delete("/api/kbs/{kb_id}/entries/{entry_id}")
async def delete_kb_entry(kb_id: int, entry_id: int) -> dict[str, Any]:
    if not knowledge.delete_entry(kb_id, entry_id):
        raise _http_error(404, "条目不存在。")
    return {"ok": True}


# ---------------------------------------------------------------------------
# YouTube cookies (one-click browser export / paste / verify)
# ---------------------------------------------------------------------------

@app.get("/api/cookies")
async def get_cookies_status() -> dict[str, Any]:
    return cookies.cookie_status()


@app.post("/api/cookies/from-browser")
async def cookies_from_browser(body: CookiesBrowserIn) -> dict[str, Any]:
    try:
        result = await asyncio.to_thread(cookies.export_from_browser, body.browser)
    except cookies.CookieError as exc:
        raise _http_error(400, exc.message)
    except Exception as exc:
        raise _http_error(500, f"读取浏览器 Cookies 失败：{exc}")
    return {"result": result, "status": cookies.cookie_status()}


@app.post("/api/cookies/paste")
async def cookies_paste(body: CookiesPasteIn) -> dict[str, Any]:
    try:
        result = cookies.save_pasted(body.content)
    except cookies.CookieError as exc:
        raise _http_error(400, exc.message)
    return {"result": result, "status": cookies.cookie_status()}


@app.post("/api/cookies/check")
async def cookies_check() -> dict[str, Any]:
    return await cookies.verify_cookies()


@app.delete("/api/cookies")
async def cookies_clear() -> dict[str, Any]:
    cookies.clear_cookies()
    return {"ok": True, "status": cookies.cookie_status()}


@app.post("/api/titles/translate")
async def translate_titles(body: TitlesTranslateIn) -> dict[str, Any]:
    """Translate video titles that have no cached Chinese version yet."""
    try:
        return await titles.translate_missing(body.kind, body.limit)
    except LLMError as exc:
        raise _http_error(400, exc.message)
    except Exception as exc:
        raise _http_error(500, f"标题翻译失败：{exc}")


@app.post("/api/cookies/export-via-terminal")
async def cookies_export_via_terminal(body: CookiesBrowserIn) -> dict[str, Any]:
    raise _http_error(400, "已停用终端代读。请在设置中选择已有文件。")


@app.post("/api/cookies/reveal-app")
async def cookies_reveal_app() -> dict[str, Any]:
    """Show the packaged TubeLens.app in Finder so it can be dragged into a settings list."""
    import subprocess
    import sys

    bundle = cookies.app_bundle_path()
    if sys.platform != "darwin" or bundle is None:
        raise _http_error(400, "当前不是打包后的 macOS 应用。")
    subprocess.run(["open", "-R", str(bundle)], check=False)
    return {"ok": True, "path": str(bundle)}


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

@app.get("/api/settings")
async def read_settings() -> dict[str, Any]:
    return {"settings": get_settings(include_secret=False)}


@app.put("/api/settings")
async def write_settings(body: SettingsIn) -> dict[str, Any]:
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    download = patch.get("download", {})
    if download.get("cookies_mode") == "file" and "cookies_file" in download:
        from pathlib import Path
        path = Path(str(download["cookies_file"])).expanduser()
        if not path.is_file() or path.stat().st_size > 5 * 1024 * 1024 or not cookies._cookie_stats_from_file(path)["has_login"]:
            raise _http_error(400, "文件不可用或缺少有效的 YouTube 登录条目，已保留原配置。")
    try:
        updated = update_settings(patch)
    except Exception as exc:
        raise _http_error(400, f"保存设置失败：{exc}")
    try:
        await manager.apply_concurrency()
    except Exception:
        pass
    return {"settings": updated}


@app.post("/api/settings/test-llm")
async def test_llm(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    current = get_settings(include_secret=True)
    llm = dict(current["llm"])
    patch = payload.get("llm") if isinstance(payload.get("llm"), dict) else payload
    if isinstance(patch, dict):
        for k in ("base_url", "model", "preset"):
            if patch.get(k) not in (None, ""):
                llm[k] = str(patch[k]).strip().rstrip("/") if k == "base_url" else str(patch[k]).strip()
        if patch.get("api_key") not in (None, ""):
            llm["api_key"] = str(patch["api_key"]).strip()
        try:
            if patch.get("temperature") is not None:
                llm["temperature"] = float(patch["temperature"])
            if patch.get("timeout") is not None:
                llm["timeout"] = int(patch["timeout"])
        except Exception:
            pass
    if not llm.get("base_url") or not llm.get("model"):
        return {"ok": False, "error": "请先填写 Base URL 与模型名称。"}
    try:
        return await test_llm_connection(llm)
    except LLMError as exc:
        return {"ok": False, "error": exc.message}
    except Exception as exc:
        return {"ok": False, "error": f"连接测试失败：{exc}"}


# ---------------------------------------------------------------------------
# Frontend (SPA) hosting
# ---------------------------------------------------------------------------

@app.get("/{full_path:path}", include_in_schema=False)
async def serve_spa(full_path: str):
    if full_path.startswith("api/") or full_path.startswith("media/"):
        raise _http_error(404, "Not Found")
    dist = config.FRONTEND_DIST.resolve()
    index = dist / "index.html"
    # Hashed build assets can be cached forever; everything else (index.html, favicon)
    # must be revalidated so a freshly built app never shows the previous UI.
    cache = "public, max-age=31536000, immutable" if full_path.startswith("assets/") else "no-cache, must-revalidate"
    if dist.exists() and full_path:
        candidate = (dist / full_path).resolve()
        try:
            if candidate.is_file() and (candidate == dist or dist in candidate.parents):
                return FileResponse(candidate, headers={"Cache-Control": cache})
        except Exception:
            pass
    if index.exists():
        return FileResponse(index, headers={"Cache-Control": "no-cache, must-revalidate"})
    return JSONResponse(
        {"message": "前端尚未构建。请运行：cd frontend && npm install && npm run build"},
        status_code=503,
    )
