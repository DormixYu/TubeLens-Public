"""Multi-connection ranged HTTP downloader for YouTube DASH streams.

yt-dlp downloads a single HTTP stream with one connection, and YouTube throttles
that stream aggressively (often < 1 MB/s). This module splits a media URL into
byte ranges and fetches them concurrently over several HTTP connections, writing
each chunk at its final offset in a preallocated file. A work queue means fast
connections automatically pick up more chunks when a slow one lags behind.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from .utils import gather_workers

_READ_BYTES = 256 * 1024
_MIN_CHUNK = 256 * 1024


class ParallelError(Exception):
    def __init__(self, message: str, *, unsupported: bool = False):
        super().__init__(message)
        self.message = message
        # unsupported=True means the server/format cannot do ranged downloads;
        # callers can safely fall back to the normal single-connection download.
        self.unsupported = unsupported


def _request_headers(headers: dict[str, str] | None, start: int, end: int) -> dict[str, str]:
    h = {str(k): str(v) for k, v in (headers or {}).items() if str(k).lower() not in ("range", "accept-encoding")}
    h["Range"] = f"bytes={start}-{end}"
    # Byte ranges must refer to the identity representation, never gzip/br.
    h["Accept-Encoding"] = "identity"
    return h


async def _probe_total(client: httpx.AsyncClient, url: str, headers: dict[str, str] | None) -> int:
    """Return total size if the server supports byte ranges, else raise ParallelError."""
    last_status = None
    last_error = ""
    for attempt in range(3):
        try:
            async with client.stream("GET", url, headers=_request_headers(headers, 0, 0)) as resp:
                last_status = resp.status_code
                if resp.status_code == 206:
                    cr = resp.headers.get("content-range") or ""
                    total = cr.rsplit("/", 1)[-1].strip() if "/" in cr else ""
                    if cr.lower() == f"bytes 0-0/{total}" and total.isdigit() and int(total) > 0:
                        return int(total)
                    raise ParallelError("服务器未返回分片总长度", unsupported=True)
                if resp.status_code in (401, 403, 410):
                    raise ParallelError(f"视频直链已失效（HTTP {resp.status_code}），请重试。")
                if resp.status_code in (200, 416):
                    raise ParallelError("服务器不支持分段下载", unsupported=True)
                body = await resp.aread()
                last_error = f"HTTP {resp.status_code}: {body[:160].decode('utf-8', 'replace')}"
        except httpx.HTTPError as exc:
            last_error = str(exc)
        if attempt < 2:
            await asyncio.sleep(0.5 * (attempt + 1))
    raise ParallelError(f"探测分段下载失败：{last_error or last_status}")


async def _fetch_chunk(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str] | None,
    dest: Path,
    start: int,
    end: int,
    retries: int,
) -> None:
    expected = end - start + 1
    req_headers = _request_headers(headers, start, end)
    last_err = ""
    for attempt in range(retries + 1):
        try:
            got = 0
            with open(dest, "r+b") as f:
                f.seek(start)
                async with client.stream("GET", url, headers=req_headers) as resp:
                    if resp.status_code == 200:
                        raise ParallelError("服务器忽略了分段请求", unsupported=True)
                    if resp.status_code != 206:
                        body = await resp.aread()
                        msg = f"HTTP {resp.status_code}: {body[:120].decode('utf-8', 'replace')}"
                        if resp.status_code in (401, 403, 410):
                            raise ParallelError(f"视频直链已失效（{msg}），请重试。")
                        raise ParallelError(msg)
                    expected_range = f"bytes {start}-{end}/{dest.stat().st_size}"
                    if resp.headers.get("content-range", "").lower() != expected_range:
                        raise ParallelError("服务器返回的分片范围与请求不符", unsupported=True)
                    async for piece in resp.aiter_bytes(_READ_BYTES):
                        if not piece:
                            continue
                        take = min(len(piece), expected - got)
                        if take > 0:
                            f.write(piece[:take])
                            got += take
                        if got >= expected:
                            break
            if got < expected:
                raise ParallelError(f"分片不完整（{got}/{expected} 字节）")
            return
        except asyncio.CancelledError:
            raise
        except ParallelError as exc:
            if exc.unsupported:
                raise
            last_err = exc.message
        except Exception as exc:  # network errors, timeouts, short reads
            last_err = str(exc)
        if attempt < retries:
            await asyncio.sleep(0.7 * (attempt + 1))
    raise ParallelError(f"分片下载失败（bytes={start}-{end}）：{last_err}")


async def parallel_download(
    url: str,
    headers: dict[str, str] | None,
    dest: Path,
    *,
    workers: int = 4,
    chunk_size: int = 10 * 1024 * 1024,
    proxy: str | None = None,
    retries: int = 3,
    progress_cb: Callable[[int, int], Any] | None = None,
) -> dict[str, Any]:
    """Download ``url`` into ``dest`` with ``workers`` parallel ranged requests."""
    workers = max(1, min(32, int(workers or 1)))
    chunk_size = max(_MIN_CHUNK, int(chunk_size or 10 * 1024 * 1024))
    limits = httpx.Limits(max_connections=workers + 4, max_keepalive_connections=workers + 2)
    timeout = httpx.Timeout(30.0, connect=20.0, read=60.0, write=30.0, pool=30.0)
    dest.parent.mkdir(parents=True, exist_ok=True)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, proxy=proxy, limits=limits) as client:
        total = await _probe_total(client, url, headers)

        # Small files: shrink chunks so every worker gets at least one chunk.
        eff_chunk = chunk_size
        if total // workers < eff_chunk:
            eff_chunk = max(_MIN_CHUNK, (total + workers - 1) // workers)
        ranges = [(s, min(total - 1, s + eff_chunk - 1)) for s in range(0, total, eff_chunk)]

        with open(dest, "wb") as f:
            f.truncate(total)

        done = 0
        lock = asyncio.Lock()
        queue: asyncio.Queue[tuple[int, int]] = asyncio.Queue()
        last_report = 0.0

        async def report(force: bool = False) -> None:
            nonlocal last_report
            if not progress_cb:
                return
            now = time.monotonic()
            if not force and now - last_report < 0.4:
                return
            last_report = now
            try:
                progress_cb(done, total)
            except Exception:
                pass

        failed: list[tuple[int, int, str]] = []
        last_error = ""

        async def worker() -> None:
            nonlocal done
            while True:
                try:
                    start, end = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    await _fetch_chunk(client, url, headers, dest, start, end, retries)
                    async with lock:
                        done += end - start + 1
                    await report()
                except ParallelError as exc:
                    if exc.unsupported:
                        raise
                    # Keep the remaining chunks going; this range is retried in the next pass.
                    failed.append((start, end, exc.message))
                finally:
                    queue.task_done()

        # A single unlucky chunk must not abort the whole transfer: gather failed
        # ranges and retry them in extra passes before giving up.
        pending = list(ranges)
        passes = 3
        for pass_no in range(passes):
            failed = []
            for item in pending:
                queue.put_nowait(item)
            await gather_workers(*(worker() for _ in range(min(workers, len(pending)))))
            await report(force=True)
            if not failed:
                break
            pending = [(s, e) for s, e, _ in failed]
            last_error = failed[0][2]
            if pass_no < passes - 1:
                await asyncio.sleep(1.2 * (pass_no + 1))
        if failed:
            raise ParallelError(f"分片下载失败（{len(failed)}/{len(ranges)} 个分片）：{last_error}")
        if done != total:
            raise ParallelError(f"下载不完整：{done}/{total} 字节")
        return {"total": total, "chunks": len(ranges), "workers": min(workers, len(ranges))}
