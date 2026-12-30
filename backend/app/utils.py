"""Small shared helpers."""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


async def gather_workers(*coroutines):
    """Stop sibling workers before propagating a failure, cancellation or pause."""
    tasks = [asyncio.create_task(coro) for coro in coroutines]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def stop_process(proc: asyncio.subprocess.Process) -> None:
    """Reap an interrupted subprocess, draining any buffered output."""
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.communicate()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def json_loads(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def slugify_title(title: str, max_len: int = 48) -> str:
    cleaned = re.sub(r"[^\w\u3400-\u9fff\-]+", "_", title or "", flags=re.UNICODE)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_.")
    if not cleaned:
        cleaned = "video"
    return cleaned[:max_len].rstrip("_.")


def human_size(num: int | float | None) -> str:
    if num is None:
        return "—"
    n = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(n)} B"
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with open(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
        Path(tmp).replace(path)
    except Exception:
        try:
            Path(tmp).unlink(missing_ok=True)
        except Exception:
            pass
        raise


def format_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "—"
    total = int(round(float(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_views(views: int | None) -> str:
    if views is None:
        return "—"
    if views >= 100_000_000:
        return f"{views / 100_000_000:.1f} 亿"
    if views >= 10_000:
        return f"{views / 10_000:.1f} 万"
    return str(views)


def fmt_upload_date(value: str | None) -> str:
    if not value:
        return ""
    v = str(value).replace("-", "")
    if len(v) >= 8 and v[:8].isdigit():
        return f"{v[:4]}-{v[4:6]}-{v[6:8]}"
    return str(value)
