"""FFprobe helpers and hard-subtitle burn-in using ffmpeg + libass."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Callable

from . import config


class MediaError(Exception):
    pass


class BurnSpaceError(MediaError):
    """Stop before the system runs out of room for database writes."""


def check_burn_space(path: Path) -> None:
    free = shutil.disk_usage(path).free
    if free < 1024 ** 3:
        raise BurnSpaceError(f"磁盘仅剩 {free / 1024**3:.2f} GiB。请腾出足够的成片空间后继续，压制将从头开始。")


def probe_media(path: Path) -> dict[str, Any]:
    ffprobe = config.get_ffprobe_bin()
    if not ffprobe:
        raise MediaError("未找到 ffprobe，无法读取媒体信息。")
    cmd = [
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise MediaError(f"ffprobe 读取失败：{(proc.stderr or proc.stdout).strip()[:300]}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = None
    try:
        duration = float(fmt.get("duration") or (v or {}).get("duration") or 0) or None
    except Exception:
        duration = None
    width = height = None
    rotation = 0
    if v:
        try:
            width = int(v.get("width") or 0) or None
            height = int(v.get("height") or 0) or None
        except Exception:
            pass
        try:
            rotation = int(float((v.get("tags") or {}).get("rotate") or 0))
        except Exception:
            rotation = 0
        for sd in v.get("side_data_list") or []:
            if "rotation" in sd:
                try:
                    rotation = int(float(sd["rotation"]))
                except Exception:
                    pass
    if rotation % 180 != 0 and width and height:
        width, height = height, width
    fps = None
    if v and v.get("avg_frame_rate") and v["avg_frame_rate"] != "0/0":
        try:
            num, den = v["avg_frame_rate"].split("/")
            fps = round(float(num) / float(den), 3) if float(den) else None
        except Exception:
            fps = None
    size = None
    try:
        size = int(fmt.get("size") or 0) or Path(path).stat().st_size
    except Exception:
        size = None
    return {
        "duration": duration,
        "width": width,
        "height": height,
        "rotation": rotation,
        "fps": fps,
        "video_codec": (v or {}).get("codec_name"),
        "audio_codec": (a or {}).get("codec_name"),
        "has_audio": a is not None,
        "format": fmt.get("format_name"),
        "size": size,
    }


def _last_lines(lines: list[str], n: int = 12) -> str:
    cleaned = [re.sub(r"\s+", " ", ln).strip() for ln in lines if ln.strip()]
    errors = [ln for ln in cleaned if re.search(r"error|invalid|denied|no space|failed to|cannot", ln, re.I)]
    return " | ".join((errors or cleaned)[-n:])[:850]


def _vt_quality(crf: int) -> int:
    """Map x264 CRF (14–28, lower = better) to VideoToolbox ``-q:v`` (higher = better)."""
    return max(45, min(85, int(round(65 + (18 - int(crf)) * 1.25))))


def _burn_attempts(encoder: str) -> list[tuple[str, bool]]:
    """Ordered ``(encoder, hardware_decode)`` attempts; libx264 is the final fallback.

    ``auto`` prefers the Apple VideoToolbox hardware path (3–4× faster on Apple
    Silicon, including hardware AV1/HEVC decode) and silently falls back to
    libx264 when hardware encode/decode is unavailable or fails.
    """
    enc = (encoder or "auto").strip().lower()
    out: list[tuple[str, bool]] = []
    if enc in ("auto", "videotoolbox", "hardware"):
        out.append(("videotoolbox", True))
        out.append(("videotoolbox", False))
    if enc in ("auto", "x264", "libx264"):
        out.append(("x264", False))
    if not out:
        out.append(("x264", False))
    return out


def _ass_style_summary(ass_path: Path) -> dict[str, Any]:
    """Read PlayRes / font name / font size (native pixels) from the ASS script."""
    out: dict[str, Any] = {}
    try:
        text = ass_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    for line in text.splitlines():
        if line.startswith("PlayResX:"):
            out["subtitle_playres_x"] = int(line.split(":", 1)[1].strip() or 0)
        elif line.startswith("PlayResY:"):
            out["subtitle_playres_y"] = int(line.split(":", 1)[1].strip() or 0)
        elif line.startswith("Style: Default"):
            parts = line.split(",")
            if len(parts) > 3:
                out["subtitle_font"] = parts[1].strip()
                try:
                    out["subtitle_font_px"] = int(float(parts[2]))
                except Exception:
                    pass
    return out


def burn_subtitles(
    source_video: Path,
    ass_path: Path,
    output_path: Path,
    *,
    duration: float | None,
    quality: str = "original",
    preset: str = "fast",
    crf: int = 18,
    encoder: str = "auto",
    source_info: dict[str, Any] | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
    layout: dict[str, Any] | None = None,
    font_files: list[Path] | None = None,
) -> dict[str, Any]:
    """Burn an ASS subtitle file into the video, returning output probe + checks.

    ``layout`` with placement "cover" paints an opaque band over burned-in
    original subtitles before drawing the Chinese ASS layer (used when OCR
    sourced the subtitles and the user wants the translation in place).
    """
    if not config.ffmpeg_has_libass():
        raise MediaError("当前 ffmpeg 不支持 libass 字幕滤镜，无法内嵌字幕。请检查 ffmpeg 安装。")
    if not source_video.exists():
        raise MediaError("找不到原视频文件。")
    if not ass_path.exists():
        raise MediaError("找不到 ASS 字幕文件。")

    ffmpeg = config.get_ffmpeg_bin()
    info = source_info or probe_media(source_video)
    src_duration = duration or info.get("duration") or 0

    config.WORK_DIR.mkdir(parents=True, exist_ok=True)
    check_burn_space(config.WORK_DIR)
    work = config.WORK_DIR / f"burn_{uuid.uuid4().hex[:10]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(ass_path, work / "sub.ass")
        fonts_sub = work / "fonts"
        font_files = font_files if font_files is not None else config.burn_fonts()
        if font_files:
            fonts_sub.mkdir(exist_ok=True)
            for ff in font_files:
                try:
                    os.symlink(ff, fonts_sub / ff.name)
                except Exception:
                    try:
                        shutil.copyfile(ff, fonts_sub / ff.name)
                    except Exception:
                        pass
        filters = []
        h = info.get("height") or 0
        if quality == "1080p" and h > 1080:
            filters.append("scale=-2:1080:flags=lanczos")
        elif quality == "720p" and h > 720:
            filters.append("scale=-2:720:flags=lanczos")
        if layout and layout.get("placement") == "cover":
            try:
                top_f = max(0.0, float(layout.get("band_top", 0.78)) - 0.006)
                bot_f = min(1.0, float(layout.get("band_bottom", 0.93)) + 0.006)
                if bot_f - top_f > 0.01:
                    filters.append(
                        f"drawbox=x=0:y=ih*{top_f:.4f}:w=iw:h=ih*{bot_f - top_f:.4f}:color=0x0D1015:t=fill"
                    )
            except Exception:
                pass
        ass_arg = "ass=sub.ass" + (":fontsdir=fonts" if fonts_sub.exists() else "")
        filters.append(ass_arg)
        filter_graph = f"[0:v]{','.join(filters)}[v]"

        out_tmp = work / "out.mp4"
        audio_codec = info.get("audio_codec")
        audio_args = ["-c:a", "copy"] if audio_codec in ("aac", "mp3", "ac3", "eac3") else ["-c:a", "aac", "-b:a", "256k"]
        attempts = _burn_attempts(encoder)
        used: tuple[str, bool] | None = None
        last_error = ""
        for attempt_no, (enc, hw_decode) in enumerate(attempts, 1):
            cmd = [ffmpeg, "-y", "-hide_banner", "-nostdin"]
            if hw_decode:
                cmd += ["-hwaccel", "videotoolbox"]
            cmd += [
                "-i", str(source_video),
                "-filter_complex", filter_graph,
                "-map", "[v]", "-map", "0:a:0?",
                "-map_metadata", "0",
            ]
            if enc == "videotoolbox":
                cmd += ["-c:v", "h264_videotoolbox", "-q:v", str(_vt_quality(crf)), "-pix_fmt", "yuv420p"]
                tag = "（硬件加速）"
            else:
                cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(int(crf)), "-pix_fmt", "yuv420p"]
                tag = ""
            cmd += [
                *audio_args,
                "-movflags", "+faststart",
                "-progress", "pipe:1", "-nostats",
                "out.mp4",
            ]
            try:
                out_tmp.unlink(missing_ok=True)
            except Exception:
                pass
            proc = subprocess.Popen(
                cmd, cwd=str(work), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
            )
            tail: list[str] = []
            diagnostics: list[str] = []
            last_pct = -1.0
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    line = line.rstrip("\n")
                    if not line:
                        continue
                    if line.startswith("speed="):
                        check_burn_space(work)
                    if re.search(r"no space left|disk full", line, re.I):
                        raise BurnSpaceError("磁盘空间不足，请清理后重新压制。")
                    if len(diagnostics) < 10 and re.search(r"error|invalid|denied|failed to|cannot", line, re.I):
                        diagnostics.append(line)
                    tail.append(line)
                    if len(tail) > 80:
                        tail = tail[-80:]
                    if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                        try:
                            us = int(line.split("=", 1)[1].strip())
                            if src_duration and src_duration > 0:
                                pct = max(0.0, min(99.0, us / 1_000_000.0 / src_duration * 100.0))
                                if progress_cb and pct - last_pct >= 0.4:
                                    last_pct = pct
                                    progress_cb(pct, f"正在重编码并烧录字幕… {pct:.0f}%{tag}")
                        except (ValueError, IndexError):
                            pass
                    elif line.startswith("speed="):
                        if progress_cb and last_pct >= 0:
                            progress_cb(last_pct, f"正在重编码并烧录字幕… {last_pct:.0f}%{tag} · {line.split('=',1)[1].strip()}")
                rc = proc.wait()
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            if rc == 0 and out_tmp.exists() and out_tmp.stat().st_size > 0:
                used = (enc, hw_decode)
                break
            if rc in (228, -28):
                raise BurnSpaceError("FFmpeg 报告写入空间不足，请清理后重新压制。")
            tail = diagnostics or tail
            last_error = f"[{enc}{'+hwdecode' if hw_decode else ''}] 退出码 {rc}：{_last_lines(tail)}"
            if attempt_no < len(attempts):
                if progress_cb:
                    progress_cb(0, f"编码方式 {enc}{'（硬件解码）' if hw_decode else ''} 不可用，自动切换备用编码器…")
        if used is None:
            raise MediaError(f"ffmpeg 字幕内嵌失败（已尝试 {len(attempts)} 种编码方式）：{last_error}")

        # Validate the temporary output before replacing a previously good burn.
        # A failed probe/duration check leaves no unregistered file behind.
        out_info = probe_media(out_tmp)
        style = _ass_style_summary(work / "sub.ass")
        checks = {
            "duration_match": bool(
                src_duration and out_info.get("duration")
                and abs(out_info["duration"] - src_duration) <= max(1.0, src_duration * 0.005)
            ),
            "source_duration": src_duration,
            "output_duration": out_info.get("duration"),
            "output_width": out_info.get("width"),
            "output_height": out_info.get("height"),
            "video_codec": out_info.get("video_codec"),
            "audio_codec": out_info.get("audio_codec"),
            "encoder": used[0] + ("+hwdecode" if used[1] else ""),
            "burned_in": True,
            **style,
        }
        if not checks["duration_match"]:
            raise MediaError(
                f"内嵌后时长校验失败：原视频 {src_duration:.2f}s，输出 {out_info.get('duration')}s。"
            )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(out_tmp, output_path)
        return {"info": out_info, "checks": checks}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def extract_frame(video: Path, at_seconds: float, out_path: Path) -> None:
    """Extract a single frame (used for verification and demo previews)."""
    ffmpeg = config.get_ffmpeg_bin()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-nostdin", "-ss", f"{at_seconds:.3f}",
        "-i", str(video), "-frames:v", "1", "-q:v", "2", str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if proc.returncode != 0 or not out_path.exists():
        raise MediaError(f"截取视频帧失败：{(proc.stderr or '')[-300:]}")
