"""YouTube download and asset packaging built on yt-dlp."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from . import config, db, parallel
from .discovery import _run_cmd, friendly_ytdlp_error, ytdlp_common_args
from .settings_store import get_settings
from .utils import stop_process, atomic_write_text, json_dumps, now_iso


class DownloadError(Exception):
    def __init__(self, message: str, *, raw: str = "", logs: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.raw = raw
        self.logs = logs or []


def _safe_rmtree(path: Path, root: Path) -> None:
    try:
        resolved = path.resolve()
        root_resolved = root.resolve()
        if root_resolved in resolved.parents:
            shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


def _rel(video_id: str, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return str(path.relative_to(config.LIBRARY_DIR / video_id)).replace("\\", "/")
    except Exception:
        return None


def _norm_lang(lang: str) -> str:
    return (lang or "").strip().lower().replace("_", "-")


def _choose_lang(keys: list[str], info_lang: str | None, preferred: str | None = None) -> str | None:
    if not keys:
        return None
    if preferred and preferred != "auto":
        p = _norm_lang(preferred)
        for k in keys:
            if _norm_lang(k) == p:
                return k
        for k in keys:
            if _norm_lang(k).startswith(p):
                return k
    orig = _norm_lang(info_lang or "")
    if orig:
        base = orig.split("-")[0]
        for k in keys:
            if _norm_lang(k) == orig:
                return k
        for k in keys:
            if _norm_lang(k).split("-")[0] == base:
                return k
    for k in keys:
        if _norm_lang(k).startswith("en"):
            return k
    return keys[0]


def pick_source_subtitle(
    manual_files: list[tuple[str, Path]],
    auto_files: list[tuple[str, Path]],
    info: dict[str, Any],
    preferred: str = "auto",
) -> tuple[str, Path, str] | None:
    info_lang = info.get("language")
    manual_langs = list((info.get("subtitles") or {}).keys())
    # Prefer keys declared by yt-dlp metadata when available.
    if manual_files:
        keys = [k for k in manual_langs if any(f[0] == k for f in manual_files)] or [f[0] for f in manual_files]
        lang = _choose_lang(keys, info_lang, preferred)
        for f_lang, f_path in manual_files:
            if f_lang == lang:
                return lang, f_path, "manual"
        return manual_files[0][0], manual_files[0][1], "manual"
    if auto_files:
        auto_langs = list((info.get("automatic_captions") or {}).keys())
        keys = [k for k in auto_langs if any(f[0] == k for f in auto_files)] or [f[0] for f in auto_files]
        lang = _choose_lang(keys, info_lang, preferred)
        for f_lang, f_path in auto_files:
            if f_lang == lang:
                return lang, f_path, "auto"
        return auto_files[0][0], auto_files[0][1], "auto"
    return None


def _sub_lang_from_name(path: Path) -> str:
    name = path.name
    if name.startswith("video."):
        rest = name[len("video."):]
        if "." in rest:
            return rest.rsplit(".", 1)[0]
    return path.stem


def _download_args(settings: dict[str, Any], source_dir: Path, url: str, merge_format: str = "mp4") -> list[str]:
    d = settings.get("download", {})
    retries = int(d.get("retries", 3))
    ffmpeg = config.get_ffmpeg_bin()
    # Multi-connection downloading: YouTube throttles a single HTTP stream, so
    # split the file into ranged chunks fetched in parallel and also allow
    # concurrent fragments for DASH/HLS sources.
    chunk_mb = int(d.get("http_chunk_size_mb", 4) or 0)
    fragments = int(d.get("concurrent_fragments", 4) or 1)
    parallel_args: list[str] = []
    if chunk_mb > 0:
        parallel_args += ["--http-chunk-size", f"{chunk_mb}M"]
    if fragments > 1:
        parallel_args += ["--concurrent-fragments", str(fragments)]
    args = config.ytdlp_cmd() + ytdlp_common_args(settings) + [
        "--newline",
        "--no-playlist",
        "-f", "bv*+ba/b",
        *parallel_args,
        "--merge-output-format", merge_format,
        "--write-info-json",
        "--write-description",
        "--write-thumbnail",
        "--convert-thumbnails", "jpg",
        "--write-subs",
        "--sub-langs", "all,-live_chat",
        "--sub-format", "srt/vtt/best",
        "--convert-subs", "srt",
        "--retries", str(retries),
        "--fragment-retries", str(retries),
        "--ffmpeg-location", ffmpeg,
        "-o", str(source_dir / "video.%(ext)s"),
        url,
    ]
    return args


def _auto_sub_args(settings: dict[str, Any], auto_dir: Path, url: str, lang: str) -> list[str]:
    return config.ytdlp_cmd() + ytdlp_common_args(settings) + [
        "--newline",
        "--no-playlist",
        "--skip-download",
        "--write-auto-subs",
        "--sub-langs", lang,
        "--sub-format", "srt/vtt/best",
        "--convert-subs", "srt",
        "--ffmpeg-location", config.get_ffmpeg_bin(),
        "-o", str(auto_dir / "video.%(ext)s"),
        url,
    ]


_PCT_RE = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
_SPEED_RE = re.compile(r"at\s+([\d.]+\s*[KMG]i?B/s)")
_ETA_RE = re.compile(r"ETA\s+([0-9:]+)")


async def _run_streaming(cmd: list[str], on_line: Callable[[str], None]) -> tuple[int, list[str]]:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, env=config.ytdlp_env()
    )
    tail: list[str] = []
    assert proc.stdout is not None
    try:
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            tail.append(line)
            if len(tail) > 100:
                tail = tail[-100:]
            try:
                on_line(line)
            except Exception:
                pass
        rc = await proc.wait()
    except BaseException:
        await stop_process(proc)
        raise
    return rc, tail


def _friendly_download_error(raw: str) -> str:
    msg = friendly_ytdlp_error(raw)
    if msg.startswith("YouTube 操作失败：") and raw:
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        err_line = next((ln for ln in reversed(lines) if "ERROR" in ln), lines[-1] if lines else "")
        if err_line:
            return f"下载失败：{err_line[:260]}"
    return msg


async def _fetch_thumbnail_fallback(url: str, dest: Path, settings: dict[str, Any]) -> bool:
    if not url:
        return False
    try:
        proxy = settings.get("download", {}).get("proxy") or None
        async with httpx.AsyncClient(timeout=25, follow_redirects=True, proxy=proxy) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and resp.content:
                dest.write_bytes(resp.content)
                return True
    except Exception:
        pass
    return False



async def _merge_media_files(files: list[Path], source_dir: Path) -> tuple[Path, str]:
    """Mux downloaded video/audio streams into video.mp4 (or video.mkv as fallback)."""
    ffmpeg = config.get_ffmpeg_bin()
    last_err = ""
    for ext, extra in (("mp4", ["-movflags", "+faststart"]), ("mkv", [])):
        out = source_dir / f"video.{ext}"
        args = [ffmpeg, "-y", "-v", "error"]
        for f in files:
            args += ["-i", str(f)]
        args += ["-c", "copy", *extra, str(out)]
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            _, err = await proc.communicate()
        except BaseException:
            await stop_process(proc)
            raise
        if proc.returncode == 0 and out.exists() and out.stat().st_size > 0:
            return out, ext
        last_err = err.decode("utf-8", errors="replace")[-400:]
        try:
            out.unlink()
        except Exception:
            pass
    raise parallel.ParallelError(f"合并音视频失败：{last_err}")


async def _parallel_download_media(
    settings: dict[str, Any],
    source_dir: Path,
    url: str,
    report: Callable[[float, str, str], None],
) -> None:
    """Resolve direct media URLs with yt-dlp, then fetch streams with ranged parallel connections."""
    d = settings.get("download", {})
    workers = int(d.get("concurrent_fragments", 8) or 1)
    chunk_mb = int(d.get("http_chunk_size_mb", 4) or 0)
    proxy = d.get("proxy") or None
    retries = int(d.get("retries", 3) or 0)

    async def resolve() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        report(2, "解析视频", "正在解析视频信息与可用格式…")
        cmd = config.ytdlp_cmd() + ytdlp_common_args(settings) + [
            "--no-playlist", "--skip-download", "-f", "bv*+ba/b", "-J", url,
        ]
        rc, out, err = await _run_cmd(cmd, timeout=150)
        if rc != 0 or not out.strip():
            raw = (err or out)[-2000:]
            raise DownloadError(friendly_ytdlp_error(err or out), raw=raw, logs=(err or out).splitlines()[-40:])
        try:
            info = json.loads(out)
        except Exception as exc:
            raise DownloadError(f"解析视频信息失败：{exc}", raw=out[:1000])
        fmts = list(info.get("requested_formats") or [])
        if not fmts and info.get("url"):
            fmts = [{
                "format_id": str(info.get("format_id") or "best"),
                "ext": info.get("ext") or "mp4",
                "url": info.get("url"),
                "http_headers": info.get("http_headers") or {},
                "filesize": info.get("filesize") or info.get("filesize_approx"),
                "vcodec": info.get("vcodec"),
                "acodec": info.get("acodec"),
                "protocol": info.get("protocol"),
            }]
        fmts = [f for f in fmts if f.get("url")]
        if not fmts:
            raise parallel.ParallelError("未找到可下载的媒体格式", unsupported=True)
        if any((f.get("protocol") or "https") not in ("https", "http") for f in fmts):
            raise parallel.ParallelError("该视频不是直链 HTTP 流，无法多路下载", unsupported=True)
        return info, fmts

    info, formats = await resolve()
    atomic_write_text(source_dir / "video.info.json", json.dumps(info, ensure_ascii=False))
    atomic_write_text(source_dir / "video.description", str(info.get("description") or ""))

    files: list[Path] = []
    n = len(formats)
    for i, f in enumerate(formats):
        fid = str(f.get("format_id") or i)
        is_audio_only = (f.get("vcodec") in (None, "none")) and f.get("acodec") not in (None, "none")
        ext = str(f.get("ext") or ("m4a" if is_audio_only else "mp4"))
        dest = source_dir / f"video.f{fid}.{ext}"
        if n == 1:
            lo, hi = 4.0, 86.0
            stage = "下载音频" if is_audio_only else "下载视频"
            label = "正在多路下载最高音质音频流…" if is_audio_only else "正在多路下载视频…"
        elif i == 0:
            lo, hi = 4.0, 64.0
            stage, label = "下载视频", "正在多路下载最高画质视频流…"
        else:
            lo, hi = 64.0, 86.0
            stage, label = "下载音频", "正在多路下载最高音质音频流…"
        started = time.monotonic()

        def make_cb(lo=lo, hi=hi, stage=stage, label=label, started=started):
            def cb(done_bytes: int, total_bytes: int) -> None:
                pct = (done_bytes / total_bytes * 100.0) if total_bytes else 0.0
                elapsed = max(0.05, time.monotonic() - started)
                speed = done_bytes / elapsed / 1024 / 1024
                eta_s = (total_bytes - done_bytes) / (done_bytes / elapsed) if done_bytes > 0 else 0
                eta = f"{int(eta_s // 60):02d}:{int(eta_s % 60):02d}" if eta_s > 0 else "--:--"
                report(lo + (hi - lo) * pct / 100.0, stage, f"{label} {pct:.1f}% · {speed:.2f}MB/s · 剩余 {eta}")
            return cb

        cur_fmt = f
        for attempt in range(3):
            try:
                await parallel.parallel_download(
                    cur_fmt["url"], cur_fmt.get("http_headers"), dest,
                    workers=workers, chunk_size=max(1, chunk_mb) * 1024 * 1024, proxy=proxy,
                    retries=retries, progress_cb=make_cb(),
                )
                break
            except parallel.ParallelError as exc:
                if exc.unsupported or attempt >= 2:
                    raise
                # Direct URLs expire / get throttled; re-resolve and retry this stream only.
                report(3, "解析视频", f"分片下载中断（{exc.message}），刷新直链后重试第 {attempt + 2} 次…")
                await asyncio.sleep(1.5 * (attempt + 1))
                _, fresh_formats = await resolve()
                match = next((x for x in fresh_formats if str(x.get("format_id")) == fid), None)
                if not match:
                    raise
                cur_fmt = match
        files.append(dest)

    report(88, "合并音视频", "正在无损合并最高画质与最高音质…")
    merged, _ext = await _merge_media_files(files, source_dir)
    for f in files:
        if f != merged:
            try:
                f.unlink()
            except Exception:
                pass

    # Assets only: thumbnail + uploader subtitles (auto-caption fallback runs later).
    report(94, "写入素材", "正在写入上传者字幕、封面与视频简介…")
    asset_cmd = config.ytdlp_cmd() + ytdlp_common_args(settings) + [
        "--no-playlist", "--skip-download", "-f", "bv*+ba/b",
        "--write-thumbnail", "--convert-thumbnails", "jpg",
        "--write-subs", "--sub-langs", "all,-live_chat", "--sub-format", "srt/vtt/best", "--convert-subs", "srt",
        "-o", str(source_dir / "video.%(ext)s"), url,
    ]
    try:
        await _run_streaming(asset_cmd, lambda _line: None)
    except Exception:
        pass


async def download_video(
    video_id: str,
    settings: dict[str, Any] | None = None,
    progress_cb: Callable[[float, str, str], None] | None = None,
) -> dict[str, Any]:
    """Download best video+audio, uploader subtitles, thumbnail and metadata."""
    settings = settings or get_settings(include_secret=True)

    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        raise DownloadError("视频不存在。")
    video = db.video_to_dict(row)
    url = video.get("url") or f"https://www.youtube.com/watch?v={video_id}"
    lib_dir = config.LIBRARY_DIR / video_id
    source_dir = lib_dir / "source"
    # Clean source directory for a fresh attempt (retries after partial failures).
    if source_dir.exists():
        _safe_rmtree(source_dir, lib_dir)
    source_dir.mkdir(parents=True, exist_ok=True)
    (source_dir / "subtitles" / "manual").mkdir(parents=True, exist_ok=True)
    (source_dir / "subtitles" / "auto").mkdir(parents=True, exist_ok=True)

    def report(pct: float, stage: str, message: str = "") -> None:
        if progress_cb:
            try:
                progress_cb(max(0.0, min(100.0, pct)), stage, message or stage)
            except Exception:
                pass

    state = {"phase": 0, "last_pct": -1.0, "saw_dest": 0, "merge": False, "assets": False}

    def on_line(line: str) -> None:
        if "has already been downloaded" in line or "Downloading item" in line:
            report(4, "下载视频", "准备下载…")
        if "[download] Destination:" in line:
            state["saw_dest"] += 1
            if state["saw_dest"] >= 2:
                state["phase"] = max(state["phase"], 1)
                state["last_pct"] = -1.0
            stage = "下载视频" if state["phase"] == 0 else "下载音频"
            report(4 + state["phase"] * 10, stage, "正在下载最高画质视频流…" if state["phase"] == 0 else "正在下载最高音质音频流…")
        m = _PCT_RE.search(line)
        if m and not state["merge"]:
            pct = float(m.group(1))
            if state["last_pct"] >= 0 and pct + 25 < state["last_pct"] and state["saw_dest"] >= 2:
                state["phase"] = min(2, state["phase"] + 1)
            state["last_pct"] = pct
            sp = _SPEED_RE.search(line)
            eta = _ETA_RE.search(line)
            extra = ""
            if sp:
                extra += f" · {sp.group(1).replace('iB', 'B')}"
            if eta:
                extra += f" · 剩余 {eta.group(1)}"
            if state["phase"] == 0:
                overall = 4 + pct * 0.60
                msg = f"正在下载最高画质视频流… {pct:.1f}%{extra}"
                stage = "下载视频"
            elif state["phase"] == 1:
                overall = 64 + pct * 0.22
                msg = f"正在下载最高音质音频流… {pct:.1f}%{extra}"
                stage = "下载音频"
            else:
                overall = 86 + pct * 0.03
                msg = f"正在下载额外音轨… {pct:.1f}%{extra}"
                stage = "下载音频"
            report(overall, stage, msg)
        elif "[Merger]" in line or "Merging formats" in line:
            state["merge"] = True
            report(89, "合并音视频", "正在无损合并最高画质与最高音质…")
        elif any(k in line for k in ("[SubtitlesConvertor]", "Writing video subtitles", "Writing video thumbnail",
                                     "Writing video description", "Writing video metadata", "Writing video info")):
            state["assets"] = True
            report(94, "写入素材", "正在写入上传者字幕、封面与视频简介…")
        elif "There are no subtitles for the requested languages" in line:
            report(94, "写入素材", "该视频没有上传者字幕，继续整理其他素材…")

    d_cfg = settings.get("download", {})
    use_parallel = int(d_cfg.get("concurrent_fragments", 8) or 1) > 1 and int(d_cfg.get("http_chunk_size_mb", 4) or 0) > 0
    tail: list[str] = []
    raw_output = ""
    rc = 0
    parallel_error: str | None = None
    if use_parallel:
        try:
            await _parallel_download_media(settings, source_dir, url, report)
        except parallel.ParallelError as exc:
            parallel_error = exc.message
            report(3, "解析视频", f"多路下载未成功（{exc.message}），改用标准下载…")
            for p in list(source_dir.glob("video.f*")) + [source_dir / "video.mp4", source_dir / "video.mkv"]:
                try:
                    p.unlink()
                except Exception:
                    pass
            use_parallel = False
        except DownloadError:
            raise
        except Exception as exc:
            # Unexpected multi-connection failure: fall back to yt-dlp's own downloader.
            parallel_error = f"{type(exc).__name__}: {exc}"
            report(3, "解析视频", f"多路下载异常（{exc}），改用标准下载…")
            for p in list(source_dir.glob("video.f*")) + [source_dir / "video.mp4", source_dir / "video.mkv"]:
                try:
                    p.unlink()
                except Exception:
                    pass
            use_parallel = False

    if not use_parallel:
        report(2, "解析视频", "正在解析视频信息与可用格式…")
        cmd = _download_args(settings, source_dir, url)
        rc, tail = await _run_streaming(cmd, on_line)
        raw_output = "\n".join(tail)
    if rc != 0:
        low = raw_output.lower()
        merge_issue = any(k in low for k in ("postprocessing", "merging", "merge", "mux", "container", "not compatible"))
        auth_issue = any(k in low for k in ("not a bot", "sign in to confirm", "cookies"))
        if merge_issue and not auth_issue:
            # Retry once with Matroska container when mp4 muxing fails.
            for p in source_dir.glob("video.*"):
                if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".part", ".temp"):
                    try:
                        p.unlink()
                    except Exception:
                        pass
            report(30, "合并音视频", "MP4 封装失败，改用 MKV 容器重试…")
            state.update({"phase": 0, "last_pct": -1.0, "saw_dest": 0, "merge": False, "assets": False})
            cmd = _download_args(settings, source_dir, url, merge_format="mkv")
            rc, tail = await _run_streaming(cmd, on_line)
            raw_output = "\n".join(tail)
        if rc != 0:
            raise DownloadError(_friendly_download_error(raw_output), raw=raw_output[-2000:], logs=tail[-40:])

    report(96, "整理素材", "正在整理上传者字幕、封面、简介与元数据…")
    info_path = source_dir / "video.info.json"
    if not info_path.exists():
        candidates = sorted(source_dir.glob("*.info.json"))
        if candidates:
            info_path = candidates[0]
        else:
            raise DownloadError("下载完成但未生成 info.json 元数据。", raw=raw_output[-1000:], logs=tail[-40:])
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except Exception:
        info = {}

    # Identify the downloaded video file.
    video_exts = {".mp4", ".mkv", ".webm", ".mov", ".flv", ".avi", ".ts", ".m4v"}
    video_files = [
        p for p in source_dir.glob("video.*")
        if p.suffix.lower() in video_exts and not p.name.endswith(".info.json")
    ]
    if not video_files:
        raise DownloadError("下载完成但未找到视频文件。", raw=raw_output[-1000:], logs=tail[-40:])
    video_files.sort(key=lambda p: p.stat().st_size, reverse=True)
    video_file = video_files[0]
    # Remove any stray secondary video files (e.g. from fallback attempts) except the chosen one.
    for p in video_files[1:]:
        try:
            p.unlink()
        except Exception:
            pass

    # Thumbnail
    thumb_path = source_dir / "video.jpg"
    if not thumb_path.exists():
        imgs = [p for p in source_dir.glob("video.*") if p.suffix.lower() in (".jpg", ".jpeg", ".webp", ".png")]
        if imgs:
            imgs.sort(key=lambda p: p.stat().st_size, reverse=True)
            try:
                imgs[0].replace(thumb_path)
            except Exception:
                pass
    if not thumb_path.exists():
        thumb_url = video.get("thumbnail_url") or info.get("thumbnail")
        if not thumb_url:
            thumbs = info.get("thumbnails") or []
            if thumbs:
                thumb_url = thumbs[-1].get("url")
        await _fetch_thumbnail_fallback(thumb_url or "", thumb_path, settings)

    # Description
    desc_path = source_dir / "video.description"
    if not desc_path.exists():
        atomic_write_text(desc_path, str(info.get("description") or video.get("description") or ""))

    # Manual subtitles: files written by the first pass in source root.
    manual_dir = source_dir / "subtitles" / "manual"
    auto_dir = source_dir / "subtitles" / "auto"
    manual_files: list[tuple[str, Path]] = []
    for p in sorted(source_dir.glob("video.*")):
        if p.suffix.lower() not in (".srt", ".vtt"):
            continue
        lang = _sub_lang_from_name(p)
        dest = manual_dir / p.name
        try:
            p.replace(dest)
        except Exception:
            dest = p
        manual_files.append((lang, dest))

    # Fallback: auto captions for translation when uploader subtitles are absent.
    auto_files: list[tuple[str, Path]] = []
    warning: str | None = None
    if not manual_files and settings.get("download", {}).get("download_auto_captions", True):
        auto_keys = list((info.get("automatic_captions") or {}).keys())
        auto_lang = _choose_lang(auto_keys, info.get("language"), None)
        if auto_lang:
            report(97, "下载自动字幕", f"未找到上传者字幕，下载 YouTube 自动字幕（{auto_lang}）作为翻译后备…")
            acmd = _auto_sub_args(settings, auto_dir, url, auto_lang)
            arc, atail = await _run_streaming(acmd, lambda _l: None)
            if arc == 0:
                for p in sorted(auto_dir.glob("video.*")):
                    if p.suffix.lower() in (".srt", ".vtt"):
                        auto_files.append((_sub_lang_from_name(p), p))
                if auto_files:
                    warning = "该视频没有上传者上传的字幕，已下载 YouTube 自动字幕作为翻译后备（质量可能低于人工字幕）。"
            if not auto_files:
                warning = "该视频没有上传者字幕，自动字幕下载也未成功；下载后可自动尝试画面字幕识别或语音识别。"
        else:
            warning = "该视频没有上传者字幕或自动字幕；下载后可自动尝试画面字幕识别或语音识别。"

    # Filter out malformed subtitle files.
    manual_files = [(l, p) for l, p in manual_files if p.exists() and p.stat().st_size > 0]
    auto_files = [(l, p) for l, p in auto_files if p.exists() and p.stat().st_size > 0]

    preferred = settings.get("download", {}).get("preferred_source_lang", "auto")
    picked = pick_source_subtitle(manual_files, auto_files, info, preferred)
    source_video_rel = _rel(video_id, video_file)
    thumb_rel = _rel(video_id, thumb_path) if thumb_path.exists() else None
    source_sub_rel = source_lang = source_kind = None
    if picked:
        source_lang, picked_path, source_kind = picked
        source_sub_rel = _rel(video_id, picked_path)

    manual_rels = [_rel(video_id, p) for _, p in manual_files]
    auto_rels = [_rel(video_id, p) for _, p in auto_files]

    # Refresh metadata from info.json when available.
    best_thumb_url = video.get("thumbnail_url")
    thumbs = info.get("thumbnails") or []
    if thumbs:
        try:
            best_thumb_url = max(thumbs, key=lambda t: int(t.get("width") or 0)).get("url") or best_thumb_url
        except Exception:
            pass
    manifest = {
        "video_id": video_id,
        "title": info.get("title") or video.get("title"),
        "channel": info.get("channel") or info.get("uploader") or video.get("channel"),
        "duration": info.get("duration") or video.get("duration"),
        "upload_date": info.get("upload_date") or video.get("upload_date"),
        "source_video": source_video_rel,
        "merge_format": video_file.suffix.lstrip("."),
        "source_subtitle": source_sub_rel,
        "source_lang": source_lang,
        "source_kind": source_kind,
        "manual_subtitles": manual_rels,
        "auto_subtitles": auto_rels,
        "thumbnail": thumb_rel,
        "description_file": _rel(video_id, desc_path),
        "info_json": _rel(video_id, info_path),
        "downloaded_at": now_iso(),
        "yt_dlp_version": config.ytdlp_version(),
        "warning": warning,
    }
    db.execute(
        """UPDATE videos SET title=?, channel=?, channel_id=?, duration=?, view_count=?, thumbnail_url=?,
           local_thumbnail=?, description=?, upload_date=?, url=?, status='downloaded', source_video=?,
           source_lang=?, source_subtitle=?, source_subtitle_kind=?, subtitle_files=?, manifest_json=?,
           error=NULL, updated_at=? WHERE video_id=?""",
        (
            manifest["title"] or video["title"], manifest["channel"], info.get("channel_id") or video.get("channel_id"),
            manifest["duration"], info.get("view_count") or video.get("view_count"), best_thumb_url,
            thumb_rel, info.get("description") or video.get("description") or "",
            manifest["upload_date"], url, source_video_rel, source_lang, source_sub_rel, source_kind,
            json_dumps(manual_rels), json_dumps(manifest), now_iso(), video_id,
        ),
    )
    report(100, "下载完成", "素材已打包到本地视频库。")
    return {
        "manifest": manifest,
        "source_video": source_video_rel,
        "source_subtitle": source_sub_rel,
        "source_lang": source_lang,
        "source_kind": source_kind,
        "manual_subtitles": manual_rels,
        "auto_subtitles": auto_rels,
        "warning": warning,
        "parallel_error": parallel_error,
        "raw_tail": tail[-20:],
    }
