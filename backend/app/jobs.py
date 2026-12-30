"""In-process async job queue for download / translate / review / burn-in."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any

from . import config, db, extractor
from .downloader import DownloadError
from .llm import LLMError
from .media import BurnSpaceError
from .pipeline import (
    PipelineError,
    _video,
    execute_burn,
    execute_download,
    execute_extract,
    execute_kb_build,
    execute_review,
    execute_translate,
)
from .settings_store import get_settings, is_llm_configured
from .utils import json_dumps, json_loads, now_iso

JOB_LABELS = {
    "download": "下载",
    "extract": "字幕识别",
    "translate": "翻译",
    "review": "审校",
    "burn": "内嵌",
    "kb_build": "知识库搭建",
}

# Job type -> execution lane. Jobs in different lanes run at the same time.
LANE_BY_TYPE = {
    "download": "download",
    "extract": "extract",
    "translate": "llm",
    "review": "llm",
    "kb_build": "llm",
    "burn": "burn",
}
DEFAULT_LANES: dict[str, int] = {"download": 2, "llm": 2, "burn": 1, "extract": 1}


def lane_concurrency() -> dict[str, int]:
    """Lane widths from settings (falls back to defaults on any read problem)."""
    try:
        pipe = get_settings(include_secret=True).get("pipeline") or {}
        raw = pipe.get("concurrency") if isinstance(pipe.get("concurrency"), dict) else {}
    except Exception:
        raw = {}
    out: dict[str, int] = {}
    for lane, dflt in DEFAULT_LANES.items():
        try:
            n = int(raw.get(lane, dflt))
        except Exception:
            n = dflt
        out[lane] = max(1, min(6, n))
    return out


def compute_completed_status(video_id: str) -> str:
    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        return "failed"
    v = db.video_to_dict(row)
    lib = config.LIBRARY_DIR / video_id
    if v.get("embedded_video") and (lib / v["embedded_video"]).exists():
        return "ready"
    if v.get("review_json") or (lib / "translation" / "review.json").exists():
        return "reviewed"
    if v.get("translated_srt") and (lib / v["translated_srt"]).exists():
        return "translated"
    if v.get("source_video") and (lib / v["source_video"]).exists():
        return "downloaded"
    return "failed"


class JobPaused(BaseException):
    """Raised inside a running job when the user asked to pause it.

    Derives from BaseException so broad ``except Exception`` blocks in the pipeline
    cannot swallow it and turn a pause into a failure.
    """


class JobManager:
    """Multi-lane job queue.

    Different kinds of work block on different resources, so they get their own
    lanes and worker pools instead of sharing one FIFO queue:

    - ``download``  waits on the network (parallel-range downloads)
    - ``llm``       waits on the translation model (translate / review / kb_build)
    - ``burn``      waits on the CPU/encoder (subtitle burn-in)
    - ``extract``   waits on the CPU (OCR / ASR subtitle recognition)

    A long burn-in therefore no longer blocks downloads or translations, and a
    new download can start while earlier videos are still being translated or
    burned in. Lane widths are configurable in settings (``pipeline.concurrency``).
    """

    def __init__(self) -> None:
        self.queues: dict[str, asyncio.Queue[int]] = {lane: asyncio.Queue() for lane in DEFAULT_LANES}
        self.workers: dict[str, list[asyncio.Task]] = {lane: [] for lane in DEFAULT_LANES}
        self._worker_busy: dict[asyncio.Task, bool] = {}
        self._waiting: dict[str, list[tuple[str, int]]] = {}
        self._worker_seq = 0
        self.concurrency: dict[str, int] = dict(DEFAULT_LANES)
        self._started = False
        self._pause_requested: set[int] = set()

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        await self.apply_concurrency()
        pending = self.recover_on_startup()
        for job_id, lane in pending:
            await self.queues[lane].put(job_id)

    async def stop(self) -> None:
        tasks = [w for ws in self.workers.values() for w in ws]
        for w in tasks:
            w.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.workers = {lane: [] for lane in DEFAULT_LANES}
        self.queues = {lane: asyncio.Queue() for lane in DEFAULT_LANES}
        self._pause_requested.clear()
        self._worker_busy.clear()
        self._started = False

    async def apply_concurrency(self) -> None:
        """Spawn or retire lane workers so pool sizes match settings."""
        desired = lane_concurrency()
        if not self._started:
            self.concurrency = desired
            return
        for lane, n in desired.items():
            live = [t for t in self.workers[lane] if not t.done() and not t.cancelling()]
            if len(live) < n:
                for _ in range(n - len(live)):
                    self._worker_seq += 1
                    t = asyncio.create_task(
                        self._worker(lane), name=f"tubelens-{lane}-{self._worker_seq}"
                    )
                    self.workers[lane].append(t)
                    t.add_done_callback(lambda task: self._worker_busy.pop(task, None))
            elif len(live) > n:
                excess = len(live) - n
                for t in live:
                    if excess <= 0:
                        break
                    if not self._worker_busy.get(t, False):
                        t.cancel()
                        excess -= 1
            self.workers[lane] = [t for t in self.workers[lane] if not t.done()]
        self.concurrency = desired

    def lane_snapshot(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for lane in DEFAULT_LANES:
            live = [t for t in self.workers.get(lane, []) if not t.done()]
            busy = sum(1 for t in live if self._worker_busy.get(t))
            out[lane] = {"workers": len(live), "busy": busy, "queued": self.queues[lane].qsize()}
        return out

    def recover_on_startup(self) -> list[tuple[int, str]]:
        """Requeue interrupted work so it continues from where it stopped.

        Returns ``(job_id, lane)`` pairs for jobs that should be put back on a queue.
        Incomplete downloads and other interrupted stages restart. Paused jobs stay paused.
        """
        rows = db.query_all("SELECT * FROM jobs WHERE status IN ('queued','running') ORDER BY id")
        pending: list[tuple[int, str]] = []
        touched: set[str] = set()
        for r in rows:
            detail = json_loads(r["detail"], {}) or {}
            detail["resumed"] = True
            db.execute(
                "UPDATE jobs SET status='queued', stage='排队中', message='恢复任务，等待执行…',"
                " error=NULL, finished_at=NULL, detail=? WHERE id=?",
                (json_dumps(detail), r["id"]),
            )
            pending.append((r["id"], LANE_BY_TYPE.get(r["type"], "llm")))
            if r["video_id"]:
                touched.add(r["video_id"])
        for vid in touched:
            status = compute_completed_status(vid)
            db.execute(
                "UPDATE videos SET status=?, error=NULL, updated_at=? WHERE video_id=?",
                (status, now_iso(), vid),
            )
        for r in rows:
            if r["type"] == "kb_build":
                detail = json_loads(r["detail"], {}) or {}
                kb_id = detail.get("kb_id")
                if kb_id:
                    db.execute(
                        "UPDATE knowledge_bases SET status='queued', updated_at=? WHERE id=? AND status IN ('queued','building')",
                        (now_iso(), kb_id),
                    )
        return pending

    async def enqueue(
        self,
        video_id: str | None,
        job_type: str,
        *,
        topic_id: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if job_type not in JOB_LABELS:
            raise ValueError(f"未知任务类型：{job_type}")
        if video_id is not None:
            existing = db.query_one(
                "SELECT id FROM jobs WHERE video_id=? AND type=? AND status IN ('queued','running','paused') ORDER BY id DESC LIMIT 1",
                (video_id, job_type),
            )
            if existing:
                return {"job_id": existing["id"], "already_active": True}
        job_id = db.execute(
            """INSERT INTO jobs(video_id, topic_id, type, status, progress, stage, message, detail, created_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (video_id, topic_id, job_type, "queued", 0, "排队中", "等待执行…", json_dumps(detail or {}), now_iso()),
        )
        lane = LANE_BY_TYPE.get(job_type, "llm")
        await self.queues[lane].put(job_id)
        return {"job_id": job_id, "already_active": False, "lane": lane}

    @staticmethod
    def _sync_kb_status(job_id: int, status: str) -> None:
        row = db.query_one("SELECT detail FROM jobs WHERE id=? AND type='kb_build'", (job_id,))
        if row:
            kb_id = json_loads(row["detail"], {}).get("kb_id")
            db.execute("UPDATE knowledge_bases SET status=?, updated_at=? WHERE id=?", (status, now_iso(), kb_id))

    def request_pause(self, job_id: int) -> dict[str, Any]:
        row = db.query_one("SELECT id, status FROM jobs WHERE id=?", (job_id,))
        if not row:
            return {"ok": False, "error": "任务不存在。"}
        if row["status"] == "queued":
            db.execute(
                "UPDATE jobs SET status='paused', stage='已暂停', message='已暂停，可随时继续' WHERE id=?",
                (job_id,),
            )
            self._sync_kb_status(job_id, "paused")
            return {"ok": True, "status": "paused"}
        if row["status"] == "running":
            self._pause_requested.add(job_id)
            db.execute("UPDATE jobs SET message=? WHERE id=?", ("正在暂停…", job_id))
            return {"ok": True, "status": "pausing"}
        return {"ok": False, "error": "任务当前不可暂停。"}

    async def resume(self, job_id: int) -> dict[str, Any]:
        row = db.query_one("SELECT id, status, type FROM jobs WHERE id=?", (job_id,))
        if not row:
            return {"ok": False, "error": "任务不存在。"}
        if row["status"] != "paused":
            return {"ok": False, "error": "任务不在暂停状态。"}
        self._pause_requested.discard(job_id)
        db.execute(
            "UPDATE jobs SET status='queued', stage='排队中', message='等待执行…', error=NULL, finished_at=NULL WHERE id=?",
            (job_id,),
        )
        self._sync_kb_status(job_id, "queued")
        await self.queues[LANE_BY_TYPE.get(row["type"], "llm")].put(job_id)
        return {"ok": True, "status": "queued"}

    def _update(
        self,
        job_id: int,
        progress: float | None = None,
        stage: str | None = None,
        message: str | None = None,
        detail_patch: dict[str, Any] | None = None,
    ) -> None:
        sets: list[str] = []
        params: list[Any] = []
        if progress is not None:
            sets.append("progress=?")
            params.append(round(max(0.0, min(100.0, float(progress))), 1))
        if stage is not None:
            sets.append("stage=?")
            params.append(str(stage)[:80])
        if message is not None:
            sets.append("message=?")
            params.append(str(message)[:400])
        if detail_patch:
            row = db.query_one("SELECT detail FROM jobs WHERE id=?", (job_id,))
            if row:
                detail = json_loads(row["detail"], {}) or {}
                detail.update(detail_patch)
                sets.append("detail=?")
                params.append(json_dumps(detail))
        if sets:
            params.append(job_id)
            db.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", params)

    async def _worker(self, lane: str) -> None:
        q = self.queues[lane]
        task = asyncio.current_task()
        while True:
            # Busy workers retire between jobs after a concurrency reduction.
            live = [w for w in self.workers[lane] if not w.done() and not w.cancelling()]
            if len(live) > self.concurrency[lane]:
                return
            job_id = await q.get()
            if task is not None:
                self._worker_busy[task] = True
            try:
                await self._process(job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # never kill the worker loop
                try:
                    db.execute(
                        "UPDATE jobs SET status='failed', error=?, finished_at=? WHERE id=? AND status IN ('queued','running')",
                        (f"任务执行器异常：{exc}", now_iso(), job_id),
                    )
                except Exception:
                    pass
            finally:
                if task is not None:
                    self._worker_busy[task] = False
                self._pause_requested.discard(job_id)
                q.task_done()

    def writing(self, vid: str) -> bool:
        return vid in self._waiting

    @asynccontextmanager
    async def reserve(self, vid: str):
        """Park conflicting jobs without occupying their lane's worker."""
        if self.writing(vid):
            raise RuntimeError("视频文件正在使用中。")
        self._waiting[vid] = []
        try:
            yield
        finally:
            for lane, pending in self._waiting.pop(vid):
                self.queues[lane].put_nowait(pending)

    async def _process(self, job_id: int) -> None:
        row = db.query_one("SELECT video_id,type,status FROM jobs WHERE id=?", (job_id,))
        if not row or row["status"] != "queued":
            return
        vid = row["video_id"]
        if not vid:
            return await self._execute(job_id)
        if self.writing(vid):
            self._waiting[vid].append((LANE_BY_TYPE[row["type"]], job_id))
            self._update(job_id, message="等待同一视频的其他操作完成…")
            return
        async with self.reserve(vid):
            await self._execute(job_id)

    async def _execute(self, job_id: int) -> None:
        row = db.query_one("SELECT * FROM jobs WHERE id=?", (job_id,))
        if not row or row["status"] != "queued":
            return
        job = db.job_to_dict(row)
        db.execute(
            "UPDATE jobs SET status='running', started_at=?, stage='开始执行', message='', progress=0, error=NULL WHERE id=?",
            (now_iso(), job_id),
        )
        job["status"] = "running"
        fn = {
            "download": execute_download,
            "extract": execute_extract,
            "translate": execute_translate,
            "review": execute_review,
            "burn": execute_burn,
            "kb_build": execute_kb_build,
        }[job["type"]]

        def cb(progress: float | None = None, stage: str | None = None, message: str | None = None, **detail_patch: Any) -> None:
            if job_id in self._pause_requested:
                raise JobPaused()
            self._update(job_id, progress, stage, message, detail_patch or None)

        try:
            result = await fn(job, cb)
        except (JobPaused, BurnSpaceError) as reason:
            self._pause_requested.discard(job_id)
            note = str(reason) or ("已暂停，继续时将从头压制" if job["type"] == "burn" else "已暂停，可随时继续")
            if job.get("video_id"):
                vid = job["video_id"]
                db.execute("UPDATE videos SET status=?, updated_at=? WHERE video_id=?",
                           (compute_completed_status(vid), now_iso(), vid))
            db.execute(
                "UPDATE jobs SET status='paused', stage='已暂停', message=? WHERE id=?",
                (note, job_id),
            )
            self._sync_kb_status(job_id, "paused")
            return
        except Exception as exc:
            await self._handle_failure(job, exc)
            return
        await self._handle_success(job, result or {})

    async def _handle_failure(self, job: dict[str, Any], exc: Exception) -> None:
        job_id = job["id"]
        video_id = job.get("video_id")
        if isinstance(exc, (PipelineError, DownloadError, LLMError)):
            msg = getattr(exc, "message", None) or str(exc)
        else:
            msg = f"任务执行失败：{exc}"
        detail_patch: dict[str, Any] = {"error_type": type(exc).__name__}
        if isinstance(exc, DownloadError):
            detail_patch["raw"] = (exc.raw or "")[:1500]
            detail_patch["logs"] = exc.logs[-30:]
        self._update(job_id, stage="失败", message=msg[:300], detail_patch=detail_patch)
        db.execute(
            "UPDATE jobs SET status='failed', error=?, finished_at=? WHERE id=?",
            (msg[:1000], now_iso(), job_id),
        )
        if video_id:
            status = compute_completed_status(video_id)
            db.execute(
                "UPDATE videos SET status=?, error=?, updated_at=? WHERE video_id=?",
                (status, msg[:800], now_iso(), video_id),
            )

    async def _handle_success(self, job: dict[str, Any], result: dict[str, Any]) -> None:
        job_id = job["id"]
        video_id = job.get("video_id")
        detail_patch: dict[str, Any] = dict(result.get("detail_patch") or {})
        db.execute("UPDATE jobs SET status='done', progress=100, finished_at=? WHERE id=?", (now_iso(), job_id))
        if not video_id:
            if detail_patch:
                row = db.query_one("SELECT detail FROM jobs WHERE id=?", (job_id,))
                current = json_loads(row["detail"], {}) if row else {}
                current.update(detail_patch)
                db.execute("UPDATE jobs SET detail=? WHERE id=?", (json_dumps(current), job_id))
            return
        video = _video(video_id)
        settings = get_settings(include_secret=True)
        pipe = settings.get("pipeline", {})
        detail = dict(job.get("detail") or {})
        detail.update(detail_patch)
        next_info: dict[str, Any] | None = None

        if job["type"] == "download":
            if video.get("source_subtitle"):
                if pipe.get("auto_translate", True):
                    if is_llm_configured(settings):
                        next_info = {
                            "type": "translate",
                            "detail": {
                                "chain_review": bool(pipe.get("auto_review", True)),
                                "chain_burn": bool(pipe.get("auto_burn", False)),
                                "auto": True,
                            },
                        }
                    else:
                        detail["auto_chain_note"] = "下载完成。尚未配置翻译模型，配置后可在视频库点击「翻译并审校」。"
                else:
                    detail["auto_chain_note"] = "下载完成，自动翻译已在设置中关闭。"
            elif video.get("source_video"):
                ex = settings.get("extract", {})
                caps = extractor.extraction_capabilities(settings)
                if ex.get("auto_extract", True) and caps["any"]:
                    next_info = {
                        "type": "extract",
                        "detail": {
                            "method": "auto",
                            "chain_translate": bool(pipe.get("auto_translate", True)),
                            "chain_review": bool(pipe.get("auto_review", True)),
                            "chain_burn": bool(pipe.get("auto_burn", False)),
                            "auto": True,
                        },
                    }
                else:
                    detail["auto_chain_note"] = "下载完成，但没有可用字幕；字幕识别未启用或当前环境不可用，可在视频详情页手动发起识别。"
            else:
                detail["auto_chain_note"] = "下载完成，但没有可用字幕，未自动翻译。"
        elif job["type"] == "extract":
            if video.get("source_subtitle"):
                if detail.get("chain_translate", True) and pipe.get("auto_translate", True):
                    if is_llm_configured(settings):
                        next_info = {
                            "type": "translate",
                            "detail": {
                                "chain_review": bool(detail.get("chain_review", pipe.get("auto_review", True))),
                                "chain_burn": bool(detail.get("chain_burn", pipe.get("auto_burn", False))),
                                "auto": True,
                            },
                        }
                    else:
                        detail["auto_chain_note"] = "字幕识别完成。尚未配置翻译模型，配置后可在视频库点击「翻译并审校」。"
                else:
                    detail["auto_chain_note"] = "字幕识别完成，自动翻译已关闭。"
        elif job["type"] == "translate":
            if detail.get("chain_review", True) and is_llm_configured(settings):
                next_info = {
                    "type": "review",
                    "detail": {"chain_burn": bool(detail.get("chain_burn", pipe.get("auto_burn", False)))},
                }
        elif job["type"] == "review":
            if detail.get("chain_burn", False):
                next_info = {"type": "burn", "detail": {}}

        if next_info:
            enq = await self.enqueue(video_id, next_info["type"], topic_id=job.get("topic_id"), detail=next_info["detail"])
            detail["auto_next"] = next_info["type"]
            detail["auto_next_job_id"] = enq["job_id"]

        if detail:
            row = db.query_one("SELECT detail FROM jobs WHERE id=?", (job_id,))
            current = json_loads(row["detail"], {}) if row else {}
            current.update(detail)
            db.execute("UPDATE jobs SET detail=? WHERE id=?", (json_dumps(current), job_id))


manager = JobManager()
