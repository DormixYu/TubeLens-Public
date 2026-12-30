"""Hardcoded (burned-in) subtitle detection via frame sampling + Apple Vision OCR.

Many YouTube videos have the creator's own subtitles burned directly into the
picture. We sample the lower band of the video at a fixed interval, OCR each
frame with the macOS Vision framework (Korean / English / Chinese / Japanese),
group consecutive identical lines into timed cues, and filter out watermarks,
logos and noise. The result is a normal source cue list that flows into the
translation and review stages.
"""
from __future__ import annotations

import difflib
import math
import os
import re
import statistics
import subprocess
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import config
from .media import MediaError, probe_media


class OCRError(Exception):
    def __init__(self, message: str, *, stats: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.stats = stats or {}


VISION_LANG_MAP = {
    "auto": ["ko-KR", "en-US", "zh-Hans", "ja-JP"],
    "ko,en": ["ko-KR", "en-US"],
    "ko": ["ko-KR"],
    "en": ["en-US"],
    "zh": ["zh-Hans"],
    "ja": ["ja-JP"],
}

_HANGUL_RE = re.compile(r"[\uac00-\ud7a3\u1100-\u11ff\u3130-\u318f]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_MEANINGFUL_RE = re.compile(r"[A-Za-z0-9\uac00-\ud7a3\u4e00-\u9fff\u3040-\u30ff]")


def ocr_available() -> tuple[bool, str]:
    """Whether the local OCR engine (macOS Vision) can be used."""
    try:
        import Vision  # noqa: F401
        import Quartz  # noqa: F401

        return True, "Apple Vision"
    except Exception:
        return False, ""


def _norm_text(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "")
    t = t.replace("\u00a0", " ")
    t = re.sub(r"[ \t]+", " ", t).strip()
    return t


def _similar(a: str, b: str) -> float:
    na = re.sub(r"[\s\W_]+", "", a).lower()
    nb = re.sub(r"[\s\W_]+", "", b).lower()
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def _vision_ocr_data(data: bytes, languages: list[str], custom_words: list[str] | None = None) -> list[dict[str, Any]]:
    """OCR one JPEG frame held in memory (no temp files on disk)."""
    import Vision  # type: ignore

    handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setRecognitionLanguages_(languages)
    req.setUsesLanguageCorrection_(True)
    if custom_words and hasattr(req, "setCustomWords_"):
        req.setCustomWords_(custom_words)
    try:
        req.setMinimumTextHeight_(0.008)
    except Exception:
        pass
    ok, err = handler.performRequests_error_([req], None)
    if not ok:
        raise OCRError(f"OCR 识别失败：{err}")
    out: list[dict[str, Any]] = []
    for obs in req.results() or []:
        try:
            cand = obs.topCandidates_(1)[0]
            text = _norm_text(str(cand.string() or ""))
            conf = float(cand.confidence())
            bb = obs.boundingBox()
            out.append({
                "text": text,
                "conf": conf,
                "x": float(bb.origin.x),
                "y": float(bb.origin.y),
                "w": float(bb.size.width),
                "h": float(bb.size.height),
            })
        except Exception:
            continue
    return out


def _frame_text(lines: list[dict[str, Any]], min_conf: float) -> tuple[str, float, dict[str, float] | None]:
    kept = [ln for ln in lines if ln["text"] and ln["conf"] >= min_conf and _MEANINGFUL_RE.search(ln["text"])]
    if not kept:
        return "", 0.0, None
    # Vision uses bottom-left origin: larger y is higher in the image.
    kept.sort(key=lambda ln: (-ln["y"], ln["x"]))
    text = "\n".join(ln["text"] for ln in kept)
    # Weighted confidence by text length.
    total_len = sum(max(1, len(ln["text"])) for ln in kept)
    conf = sum(ln["conf"] * max(1, len(ln["text"])) for ln in kept) / max(1, total_len)
    x0 = min(ln["x"] for ln in kept)
    y0 = min(ln["y"] for ln in kept)
    x1 = max(ln["x"] + ln["w"] for ln in kept)
    y1 = max(ln["y"] + ln["h"] for ln in kept)
    return text, conf, {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def _detect_language(text: str) -> str:
    hangul = len(_HANGUL_RE.findall(text))
    kana = len(_KANA_RE.findall(text))
    cjk = len(_CJK_RE.findall(text))
    latin = len(_LATIN_RE.findall(text))
    total = hangul + kana + cjk + latin
    if total == 0:
        return "unknown"
    if hangul / total >= 0.25:
        return "ko"
    if kana / total >= 0.2:
        return "ja"
    if cjk / total >= 0.4 and cjk > latin:
        return "zh"
    if latin / total >= 0.4:
        return "en"
    if cjk > 0:
        return "zh"
    return "unknown"


def _iter_jpeg_frames(stream: Any, chunk_size: int = 1 << 16):
    """Yield complete JPEG frames from a byte stream (ffmpeg image2pipe output)."""
    buf = bytearray()
    while True:
        chunk = stream.read1(chunk_size) if hasattr(stream, "read1") else stream.read(chunk_size)
        if not chunk:
            break
        buf += chunk
        while True:
            start = buf.find(b"\xff\xd8")
            if start < 0:
                # Keep a trailing 0xFF: it may be the first byte of a marker.
                if len(buf) > 1:
                    del buf[:-1]
                break
            end = buf.find(b"\xff\xd9", start + 2)
            if end < 0:
                if start > 0:
                    del buf[:start]
                break
            yield bytes(buf[start:end + 2])
            del buf[:end + 2]


def _build_vf(w: int, h: int, top_frac: float, interval: float, width: int) -> str:
    crop_y = int(h * top_frac)
    crop_y -= crop_y % 2
    crop_h = h - crop_y
    crop_h -= crop_h % 2
    if crop_h < 16:
        raise OCRError("视频分辨率过小，不能识别画面字幕。")
    scale_w = min(width, w if w <= width else width)
    scale_w -= scale_w % 2
    return (
        f"fps={1.0 / interval:.5f},"
        f"crop={w}:{crop_h}:0:{crop_y},"
        f"scale={scale_w}:-2:flags=bicubic"
    )


def _ocr_segment(
    video: Path,
    ffmpeg: str,
    vf: str,
    start: float,
    length: float,
    langs: list[str],
    per_line_min: float,
    on_frame: Callable[[], None],
    stop: threading.Event,
    custom_words: list[str] | None = None,
) -> list[tuple[str, float, dict[str, float] | None]]:
    """Decode one time segment with ffmpeg, OCR each piped JPEG frame in memory.

    Frames are streamed through a pipe straight into Apple Vision, so nothing is
    written to disk (no thousands of temp images to clean up).
    """
    cmd = [ffmpeg, "-y", "-hide_banner", "-nostdin", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    if length > 0:
        cmd += ["-t", f"{length:.3f}"]
    cmd += [
        "-i", str(video), "-an", "-sn", "-vf", vf,
        "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    out: list[tuple[str, float, dict[str, float] | None]] = []
    err_chunks: list[bytes] = []

    def drain_stderr() -> None:
        try:
            if proc.stderr is not None:
                for part in iter(lambda: proc.stderr.read(4096), b""):
                    if len(err_chunks) < 8:
                        err_chunks.append(part)
        except Exception:
            pass

    err_thread = threading.Thread(target=drain_stderr, daemon=True)
    err_thread.start()
    try:
        assert proc.stdout is not None
        for jpeg in _iter_jpeg_frames(proc.stdout):
            if stop.is_set():
                break
            on_frame()
            try:
                lines = _vision_ocr_data(jpeg, langs, custom_words)
                out.append(_frame_text(lines, per_line_min))
            except OCRError:
                raise
            except Exception:
                out.append(("", 0.0, None))
        rc = proc.wait(timeout=3600)
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
        err_thread.join(timeout=2)
    if rc != 0 and not stop.is_set():
        tail = b"".join(err_chunks).decode("utf-8", "replace")[-300:]
        raise OCRError(f"抽取视频帧失败：{tail}")
    return out


def _refine_ocr_cues(
    cues: list[dict[str, Any]],
    *,
    interval_s: float,
    duration_ms: int,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Make OCR-derived cue timing readable.

    Frame sampling quantizes cue boundaries to the sampling grid (about 0.7s for
    long videos), so fast-cut captions arrive as a stream of one-frame fragments.
    Two fixes, applied only when the captions are actually rapid:

    1. Merge rapid fragments: consecutive cues separated by tiny gaps are joined
       into sentence-sized cues (bounded by duration and character count) so the
       translated Chinese reads as complete lines instead of flashing fragments.
    2. Absorb following silence: remaining short cues are extended into the gap
       before the next cue (never overlapping it) up to a comfortable reading time.
    """
    out = [dict(c) for c in cues]
    info = {"fragments_before": len(out), "merged_groups": 0, "extended": 0}
    if not out:
        return out, info

    durs = sorted(c["end_ms"] - c["start_ms"] for c in out)
    median_dur = durs[len(durs) // 2]
    short_share = sum(1 for d in durs if d < 800) / len(durs)
    rapid = len(out) >= 8 and (short_share >= 0.30 or median_dur < 1000)
    if not rapid:
        return out, info

    gap_join_ms = max(450, int(interval_s * 1000 * 0.75))
    max_group_ms = 2600
    max_group_chars = 36
    max_fragments = 4
    end_punct = ("?", "!", ".", "…", "？", "！", "。")

    def flat(text: str) -> str:
        return re.sub(r"\s+", " ", text.replace("\n", " ")).strip()

    grouped: list[dict[str, Any]] = []
    i = 0
    while i < len(out):
        g = out[i]
        text = flat(g["text"])
        start, end = g["start_ms"], g["end_ms"]
        frags = 1
        j = i + 1
        while j < len(out) and frags < max_fragments:
            nxt = out[j]
            gap = nxt["start_ms"] - end
            if gap > gap_join_ms or gap < -50:
                break
            nxt_text = flat(nxt["text"])
            if nxt["end_ms"] - start > max_group_ms:
                break
            if len(text) + 1 + len(nxt_text) > max_group_chars:
                break
            # A finished sentence followed by a pause starts a new cue.
            if text.endswith(end_punct) and gap >= 100:
                break
            text = f"{text} {nxt_text}".strip()
            end = max(end, nxt["end_ms"])
            frags += 1
            j += 1
        ng = dict(g)
        ng["text"] = text
        ng["start_ms"] = start
        ng["end_ms"] = end
        if frags > 1:
            info["merged_groups"] += 1
            # Keep the tightest boxes of the first fragment for band estimation.
        grouped.append(ng)
        i = j
    out = grouped

    # Extend short cues into the following silence for comfortable reading.
    for k, c in enumerate(out):
        dur = c["end_ms"] - c["start_ms"]
        chars = len(re.sub(r"\s+", "", c["text"]))
        want = max(900, min(2400, chars * 110))
        if dur >= want:
            continue
        next_start = out[k + 1]["start_ms"] if k + 1 < len(out) else duration_ms
        room = next_start - 40 - c["end_ms"]
        if room <= 0:
            continue
        c["end_ms"] = c["end_ms"] + min(want - dur, room)
        info["extended"] += 1
    info["fragments_after"] = len(out)
    return out, info


def extract_hardcoded_subtitles(
    video_path: Path,
    settings: dict[str, Any],
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """OCR burned-in subtitles and return cues + metadata.

    Returns a dict: {cues: list[dict(start_ms,end_ms,text)], language, band,
    stats}. Raises OCRError when no stable subtitle text is found.
    """
    ok, engine = ocr_available()
    if not ok:
        raise OCRError("当前环境不支持画面字幕识别：需要 macOS 自带的 Vision 框架（pyobjc-framework-Vision）。")

    ex = settings.get("extract", {})
    min_conf = float(ex.get("ocr_min_confidence", 0.4))
    region = ex.get("ocr_region", "bottom")
    langs = VISION_LANG_MAP.get(str(ex.get("ocr_langs") or "auto"), VISION_LANG_MAP["auto"])
    base_interval = float(ex.get("ocr_interval", 0.5))

    def report(pct: float, msg: str) -> None:
        if progress_cb:
            try:
                progress_cb(max(0.0, min(100.0, pct)), msg)
            except Exception:
                pass

    try:
        info = probe_media(video_path)
    except MediaError as exc:
        raise OCRError(str(exc)) from exc
    duration = float(info.get("duration") or 0)
    width = int(info.get("width") or 0)
    height = int(info.get("height") or 0)
    if duration <= 0 or width <= 0 or height <= 0:
        raise OCRError("无法读取视频时长或分辨率，不能识别画面字幕。")
    vertical = height > width

    if region == "full":
        top_frac = 0.0
    elif region == "lower_half":
        top_frac = 0.45
    else:
        top_frac = 0.58 if not vertical else 0.62
    region_h_frac = 1.0 - top_frac

    # Keep the number of sampled frames reasonable for long videos.
    interval = base_interval
    if duration / interval > 2400:
        interval = max(interval, min(1.5, duration / 2200.0))
    interval = round(interval, 3)

    total_est = max(1, int(round(duration / interval)))
    vf = _build_vf(width, height, top_frac, interval, 1280 if not vertical else 720)
    codec = str(info.get("video_codec") or "").lower()
    ffmpeg = config.ffmpeg_decode_bin("libdav1d" if codec == "av1" else None)

    # Long videos: decode several time-aligned segments in parallel. Frames are
    # piped straight into Vision OCR (no temp image files on disk).
    workers = max(1, min(4, (os.cpu_count() or 2) // 2))
    segments: list[tuple[float, float]] = []
    if workers > 1 and total_est >= 120:
        frames_per_seg = math.ceil(total_est / workers)
        seg_len = frames_per_seg * interval
        start = 0.0
        while start < duration - 0.05 and len(segments) < workers * 2:
            segments.append((start, min(seg_len, duration - start)))
            start += seg_len
    if not segments:
        segments = [(0.0, 0.0)]  # single full pass
    parallel = len(segments) > 1
    how = f"{len(segments)} 路并行解码" if parallel else "解码中"
    report(1, f"正在识别画面字幕（每 {interval:g} 秒 1 帧，约 {total_est} 帧，{how}）…")

    per_line_min = max(0.2, min_conf - 0.25)
    stop = threading.Event()
    lock = threading.Lock()
    seen_frames = [0]
    last_report = [0.0]
    started = time.monotonic()

    def on_frame() -> None:
        with lock:
            seen_frames[0] += 1
            n = seen_frames[0]
            now = time.monotonic()
            if now - last_report[0] < 0.5 and n < total_est:
                return
            last_report[0] = now
        pct = 1 + 84 * min(n, total_est) / total_est
        speed = n / max(0.05, now - started)
        report(pct, f"识别画面字幕 {min(n, total_est)}/{total_est} 帧…（{speed:.1f} 帧/秒，{how}）")

    results: list[list[tuple[str, float, dict[str, float] | None]]] = [[] for _ in segments]
    errors: list[BaseException] = []

    def run_segment(idx: int) -> None:
        start, length = segments[idx]
        try:
            results[idx] = _ocr_segment(
                video_path, ffmpeg, vf, start, length, langs, per_line_min, on_frame, stop, settings.get("recognition_terms"),
            )
        except BaseException as exc:  # noqa: BLE001 - propagate to the caller below
            errors.append(exc)
            stop.set()

    if parallel:
        with ThreadPoolExecutor(max_workers=len(segments)) as pool:
            list(pool.map(run_segment, range(len(segments))))
    else:
        run_segment(0)
    if errors:
        exc = errors[0]
        # JobPaused / cancellation deliberately inherit BaseException. Never
        # turn those control-flow signals into a failed OCR job.
        if not isinstance(exc, Exception):
            raise exc
        if isinstance(exc, OCRError):
            raise exc
        raise OCRError(f"画面字幕识别失败：{exc}") from exc

    per_frame: list[tuple[str, float, dict[str, float] | None]] = [f for part in results for f in part]
    n_frames = len(per_frame)
    if n_frames == 0:
        raise OCRError("视频没有可抽取的画面帧。")
    report(85, f"共识别 {n_frames} 帧画面，正在整理字幕时间轴（{engine}）…")

    # ---- Group consecutive identical frames into cues ----------------------
    groups: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None

    def close_group(end_idx: int) -> None:
        nonlocal active
        if active is None:
            return
        g = active
        g["end_i"] = end_idx
        groups.append(g)
        active = None

    for i, (text, conf, box) in enumerate(per_frame):
        if text and active is not None:
            ratio = _similar(text, active["text"])
            if ratio >= 0.86:
                active["end_i"] = i
                active["conf_sum"] += conf * max(1, len(text))
                active["weight"] += max(1, len(text))
                active["frames"] += 1
                if len(text) > len(active["text"]) and ratio >= 0.92:
                    active["text"] = text
                if box:
                    active["boxes"].append(box)
                continue
        if active is not None:
            close_group(i - 1)
        if text:
            active = {
                "text": text,
                "start_i": i,
                "end_i": i,
                "conf_sum": conf * max(1, len(text)),
                "weight": max(1, len(text)),
                "frames": 1,
                "boxes": [box] if box else [],
            }
    if active is not None:
        close_group(len(per_frame) - 1)

    total_groups = len(groups)
    if total_groups == 0:
        raise OCRError("画面中没有检测到字幕文字（可能没有硬字幕，或字幕不在画面底部）。", stats={"frames": n_frames})

    # ---- Filter noise, watermarks and static logos --------------------------
    def box_center_x(g: dict[str, Any]) -> float | None:
        if not g["boxes"]:
            return None
        xs0 = statistics.median(b["x0"] for b in g["boxes"])
        xs1 = statistics.median(b["x1"] for b in g["boxes"])
        return (xs0 + xs1) / 2.0

    def box_width(g: dict[str, Any]) -> float:
        if not g["boxes"]:
            return 0.0
        return statistics.median(b["x1"] - b["x0"] for b in g["boxes"])

    # frequency of each normalized text (to drop persistent watermarks)
    freq: dict[str, int] = {}
    for g in groups:
        key = re.sub(r"[\s\W_]+", "", g["text"]).lower()
        freq[key] = freq.get(key, 0) + 1

    kept: list[dict[str, Any]] = []
    dropped = {"low_conf": 0, "short": 0, "position": 0, "static": 0}
    for g in groups:
        start_ms = int(round(g["start_i"] * interval * 1000))
        end_ms = int(round((g["end_i"] + 1) * interval * 1000))
        end_ms = min(end_ms, int(duration * 1000))
        text = g["text"].strip()
        mean_conf = g["conf_sum"] / max(1, g["weight"])
        if mean_conf < min_conf:
            dropped["low_conf"] += 1
            continue
        if end_ms - start_ms < 300 or not _MEANINGFUL_RE.search(text):
            dropped["short"] += 1
            continue
        key = re.sub(r"[\s\W_]+", "", text).lower()
        if total_groups >= 8 and freq.get(key, 0) > max(4, total_groups * 0.45):
            dropped["static"] += 1
            continue
        cx = box_center_x(g)
        bw = box_width(g)
        if cx is not None and (cx < 0.22 or cx > 0.78) and len(text) <= 18:
            dropped["position"] += 1
            continue
        if bw and bw < 0.06 and len(text) <= 3:
            dropped["position"] += 1
            continue
        g["start_ms"] = start_ms
        g["end_ms"] = end_ms
        g["conf"] = round(mean_conf, 3)
        kept.append(g)

    # Merge overlapping / too-close duplicates caused by flicker.
    kept.sort(key=lambda g: (g["start_ms"], g["end_ms"]))
    merged: list[dict[str, Any]] = []
    for g in kept:
        if merged:
            prev = merged[-1]
            gap = g["start_ms"] - prev["end_ms"]
            if gap <= max(120, interval * 300) and _similar(g["text"], prev["text"]) >= 0.9:
                prev["end_ms"] = max(prev["end_ms"], g["end_ms"])
                prev["conf"] = max(prev["conf"], g["conf"])
                continue
            # resolve overlap
            if g["start_ms"] < prev["end_ms"]:
                g["start_ms"] = prev["end_ms"]
            if g["end_ms"] - g["start_ms"] < 250:
                continue
        merged.append(g)

    merged, refine_info = _refine_ocr_cues(merged, interval_s=interval, duration_ms=int(duration * 1000))

    # Frame sampling can only see text on sampled frames, so shift every cue by half a
    # sample towards the real appear / disappear moment and never overlap the next cue.
    half = int(interval * 500)
    for i, g in enumerate(merged):
        start = max(0, int(g["start_ms"]) - half)
        end = int(g["end_ms"]) + half
        if i + 1 < len(merged):
            end = min(end, int(merged[i + 1]["start_ms"]) - 20)
        g["start_ms"] = start
        g["end_ms"] = max(start + 250, end)

    total_chars = sum(len(re.sub(r"\s+", "", g["text"])) for g in merged)
    speech_span = sum(g["end_ms"] - g["start_ms"] for g in merged) / 1000.0
    min_cues = 2 if duration >= 8 else 1
    stats = {
        "frames": n_frames,
        "interval": interval,
        "groups": total_groups,
        "cues": len(merged),
        "chars": total_chars,
        "coverage": round(speech_span / max(1.0, duration), 3),
        "mean_confidence": round(
            sum(g["conf"] * len(g["text"]) for g in merged) / max(1, sum(len(g["text"]) for g in merged)), 3
        ) if merged else 0.0,
        "dropped": dropped,
        "refined": refine_info,
    }
    if len(merged) < min_cues or total_chars < 12 or speech_span / max(1.0, duration) < 0.02:
        raise OCRError(
            "画面中没有检测到稳定的字幕文本（可能没有硬字幕，或字幕不在画面底部）。",
            stats=stats,
        )

    # ---- Language + band geometry -------------------------------------------
    language = _detect_language("\n".join(g["text"] for g in merged))
    tops: list[float] = []
    bottoms: list[float] = []
    for g in merged:
        if not g["boxes"]:
            continue
        y0 = statistics.median(b["y0"] for b in g["boxes"])
        y1 = statistics.median(b["y1"] for b in g["boxes"])
        # convert crop-local bottom-left normalized coords to full-frame top-origin fractions
        top_full = top_frac + (1.0 - y1) * region_h_frac
        bottom_full = top_frac + (1.0 - y0) * region_h_frac
        tops.append(top_full)
        bottoms.append(bottom_full)
    if tops:
        band_top = max(0.45, min(0.92, statistics.median(tops)))
        band_bottom = max(band_top + 0.03, min(0.985, statistics.median(bottoms)))
    else:
        band_top, band_bottom = 0.78, 0.93

    cues = []
    for i, g in enumerate(merged):
        cue = {
            "index": i + 1,
            "start_ms": g["start_ms"],
            "end_ms": g["end_ms"],
            "text": g["text"],
        }
        boxes = g.get("boxes") or []
        if boxes:
            # Each group stores Vision's boxes under x0/y0/x1/y1. Use their
            # medians, just like the whole-band estimate above; x/y/w/h were
            # never populated on the group and always collapsed to zero.
            x0 = statistics.median(b["x0"] for b in boxes)
            x1 = statistics.median(b["x1"] for b in boxes)
            y0 = statistics.median(b["y0"] for b in boxes)
            y1 = statistics.median(b["y1"] for b in boxes)
            top_full = top_frac + (1.0 - y1) * region_h_frac
            bottom_full = top_frac + (1.0 - y0) * region_h_frac
            cue["pos"] = {
                "top": round(max(0.0, min(1.0, top_full)), 4),
                "bottom": round(max(0.0, min(1.0, bottom_full)), 4),
                "cx": round(max(0.0, min(1.0, (x0 + x1) / 2.0)), 4),
            }
        cues.append(cue)
    report(100, f"画面字幕识别完成：{len(cues)} 条（{language}），平均置信度 {stats['mean_confidence']:.2f}。")
    return {
        "cues": cues,
        "language": language,
        "band": {"top": round(band_top, 4), "bottom": round(band_bottom, 4)},
        "stats": stats,
        "engine": engine,
    }
