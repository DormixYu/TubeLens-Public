"""Source subtitle acquisition when YouTube has no usable subtitles.

Resolution order for ``method="auto"``:
1. Soft subtitle tracks muxed inside the video container (``embedded``)
2. Burned-in subtitles recognized from frames (``ocr``)
3. Speech recognition on the audio track (``asr``)

OCR and ASR can be reordered with the ``extract.prefer`` setting.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from bisect import bisect_left
from contextlib import nullcontext
from itertools import accumulate
from pathlib import Path
from typing import Any, Callable

from . import asr, config, db, knowledge, ocr, quality, versions
from .media import MediaError, probe_media
from .subtitle import Cue, cues_to_srt, parse_subtitle_file
from .utils import atomic_write_text, json_dumps, now_iso

TEXT_SUB_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text", "microdvd", "subviewer", "jacosub", "sami", "realtext", "vplayer", "mpl2", "pjs", "stl"}
METHOD_LABELS = {
    "fusion": "画面 OCR + 语音融合",
    "manual": "上传者字幕",
    "auto": "YouTube 自动字幕",
    "embedded": "内嵌软字幕",
    "ocr": "画面字幕识别",
    "asr": "语音识别",
}


class ExtractError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _norm_lang(lang: str | None) -> str:
    v = (lang or "").strip().lower().replace("_", "-")
    if not v or v in ("und", "unknown", "auto"):
        return "unknown"
    base = v.split("-")[0]
    if base in ("zh", "en", "ko", "ja", "fr", "de", "es", "ru"):
        return base
    return v[:12]


def extraction_capabilities(settings: dict[str, Any]) -> dict[str, Any]:
    ex = settings.get("extract", {})
    ocr_ok, ocr_engine = ocr.ocr_available()
    asr_caps = asr.asr_capabilities(settings)
    use_ocr = bool(ex.get("use_ocr", True)) and ocr_ok
    use_asr = bool(ex.get("use_asr", True)) and (asr_caps["local"] or asr_caps["api"])
    use_embedded = bool(ex.get("use_embedded", True)) and bool(config.get_ffprobe_bin())
    return {
        "embedded": use_embedded,
        "ocr": use_ocr,
        "fusion": use_ocr and use_asr,
        "ocr_engine": ocr_engine if ocr_ok else "",
        "asr": use_asr,
        "asr_local": asr_caps["local"],
        "asr_api": asr_caps["api"],
        "any": use_embedded or use_ocr or use_asr,
    }


def probe_subtitle_streams(path: Path) -> list[dict[str, Any]]:
    ffprobe = config.get_ffprobe_bin()
    if not ffprobe:
        return []
    cmd = [
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_entries", "stream=index,codec_name:stream_tags=language,title",
        "-select_streams", "s", str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            return []
        data = json.loads(proc.stdout or "{}")
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for s in data.get("streams") or []:
        tags = s.get("tags") or {}
        out.append({
            "index": int(s.get("index")),
            "codec": str(s.get("codec_name") or ""),
            "language": tags.get("language") or "",
            "title": tags.get("title") or "",
        })
    return out


def _extract_embedded(video_path: Path, work: Path) -> tuple[list[Cue], str, dict[str, Any]]:
    streams = probe_subtitle_streams(video_path)
    text_streams = [s for s in streams if s["codec"] in TEXT_SUB_CODECS]
    if not text_streams:
        if streams:
            raise ExtractError("视频内嵌的字幕轨是图形字幕（如 PGS），无法直接转成文本。")
        raise ExtractError("视频容器里没有内嵌字幕轨。")
    ffmpeg = config.get_ffmpeg_bin()
    last_err = ""
    for s in text_streams[:4]:
        out = work / f"embedded_{s['index']}.srt"
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-nostdin", "-loglevel", "error",
            "-i", str(video_path), "-map", f"0:{s['index']}", "-c:s", "srt", str(out),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except Exception as exc:
            last_err = str(exc)
            continue
        if proc.returncode != 0 or not out.exists() or out.stat().st_size == 0:
            last_err = (proc.stderr or "")[-200:]
            continue
        try:
            cues = parse_subtitle_file(out, auto=False)
        except Exception as exc:
            last_err = str(exc)
            cues = []
        if cues:
            lang = _norm_lang(s.get("language") or "")
            return cues, lang, {"stream_index": s["index"], "codec": s["codec"], "title": s["title"]}
    raise ExtractError(f"内嵌字幕轨提取失败：{last_err[:160] or '没有可解析的文本'}。")


def _to_cues(raw_cues: list[dict[str, Any]]) -> list[Cue]:
    out: list[Cue] = []
    for i, c in enumerate(raw_cues):
        text = str(c.get("text") or "").strip()
        if not text:
            continue
        out.append(Cue(index=len(out) + 1, start_ms=int(c["start_ms"]), end_ms=int(c["end_ms"]), text=text))
    return out


def _merge_ocr_asr(ocr_cues: list[Cue], asr_cues: list[Cue], overlap_ms: int = 400) -> list[Cue]:
    """Combine picture text and speech: OCR wins where they overlap, ASR fills the gaps."""
    merged = list(ocr_cues)
    # Among OCR cues starting early enough, only the latest end matters.
    ordered = sorted(ocr_cues, key=lambda cue: cue.start_ms)
    starts = [cue.start_ms for cue in ordered]
    latest_end = list(accumulate((cue.end_ms for cue in ordered), max))
    for a in asr_cues:
        count = bisect_left(starts, a.end_ms - overlap_ms)
        if not count or a.start_ms >= latest_end[count - 1] - overlap_ms:
            merged.append(a)
    merged.sort(key=lambda c: (c.start_ms, c.end_ms))
    return [Cue(index=i, start_ms=c.start_ms, end_ms=c.end_ms, text=c.text) for i, c in enumerate(merged, 1)]


def _remap_fusion_positions(
    ocr_raw_cues: list[dict[str, Any]], merged: list[Cue]
) -> list[dict[str, Any]]:
    """Map original OCR positions onto the re-indexed OCR+ASR timeline."""
    by_cue = {
        (int(c["start_ms"]), int(c["end_ms"]), str(c.get("text") or "").strip()): c.get("pos")
        for c in ocr_raw_cues
        if c.get("pos")
    }
    out: list[dict[str, Any]] = []
    for cue in merged:
        pos = by_cue.get((cue.start_ms, cue.end_ms, cue.text))
        if pos:
            out.append({"index": cue.index, **pos})
    return out


def _extract_fusion(
    video_id: str,
    lib: Path,
    video: dict[str, Any],
    video_path: Path,
    settings: dict[str, Any],
    duration: float,
    report: Callable[[float, str], None],
) -> dict[str, Any]:
    """Run picture OCR and speech recognition together and merge both timelines."""
    caps = extraction_capabilities(settings)
    results: dict[str, tuple[list[Cue], str | None, dict[str, Any]]] = {}
    attempts: list[dict[str, Any]] = []
    ocr_raw_cues: list[dict[str, Any]] = []

    if caps.get("ocr") and ocr.ocr_available()[0]:
        try:
            report(2, "识别画面字幕（含画面中的特效字幕）…")
            res = ocr.extract_hardcoded_subtitles(
                video_path, settings, progress_cb=lambda p, m: report(p * 0.5, m)
            )
            ocr_raw_cues = list(res["cues"])
            cues = _to_cues(ocr_raw_cues)
            if not cues:
                raise ExtractError("没有识别到画面字幕。")
            results["ocr"] = (
                cues,
                _norm_lang(res.get("language")),
                {"provider": res.get("engine"), "band": res.get("band")},
            )
            attempts.append({"method": "ocr", "ok": True, "cues": len(cues)})
        except Exception as exc:
            attempts.append({"method": "ocr", "ok": False, "error": str(exc)[:200]})
    if caps.get("asr"):
        try:
            report(52, "识别音轨语音…")
            res = asr.transcribe_video(
                video_path, settings, progress_cb=lambda p, m: report(50 + p * 0.5, m)
            )
            cues = _to_cues(res["cues"])
            if not cues:
                raise ExtractError("没有识别到字幕文本。")
            results["asr"] = (cues, _norm_lang(res.get("language")), {"provider": res.get("provider"), "model": res.get("model")})
            attempts.append({"method": "asr", "ok": True, "cues": len(cues)})
        except Exception as exc:
            attempts.append({"method": "asr", "ok": False, "error": str(exc)[:200]})
    if not results:
        detail = "，".join(a["error"] for a in attempts)
        raise ExtractError(detail or "画面 OCR 与语音识别均不可用。")

    ocr_cues = results.get("ocr", ([], None, {}))[0]
    asr_cues = results.get("asr", ([], None, {}))[0]
    merged, graphics = quality.layers(ocr_cues, asr_cues)
    if not merged:
        raise ExtractError("未识别到字幕。")
    lang = next((v[1] for v in results.values() if v[1] and v[1] != "unknown"), "unknown")
    method = "fusion" if len(results) == 2 else next(iter(results))
    positions = [p for p in _remap_fusion_positions(ocr_raw_cues, merged) if p["index"] not in graphics]
    positions.extend({"index": idx, "top": 0.18, "bottom": 0.2, "cx": 0.5} for idx in graphics)
    meta = {
        "attempts": attempts,
        "graphics": graphics,
        "cue_positions": positions,
        "fusion": {k: len(v[0]) for k, v in results.items()},
        "band": results.get("ocr", ([], None, {}))[2].get("band"),
    }
    if method != "fusion":
        meta.update(results[method][2])
    rel = _save_extraction(video_id, lib, video, method, lang, merged, meta)
    report(100, f"{METHOD_LABELS[method]}完成：{len(merged)} 条字幕。")
    return {
        "method": method,
        "language": lang,
        "file": rel,
        "cues": len(merged),
        "meta": meta,
        "attempts": attempts,
        "duration": duration,
    }


def _save_extraction(video_id: str, lib: Path, video: dict[str, Any], method: str, lang: str, cues: list[Cue], meta: dict[str, Any]) -> str:
    sub_root = lib / "source" / "subtitles"
    out_dir = sub_root / method
    out_dir.mkdir(parents=True, exist_ok=True)
    fname = f"video.{lang if lang and lang != 'unknown' else 'und'}.srt"
    srt_path = out_dir / fname
    extra = (str(srt_path.relative_to(lib)), str((out_dir / "extract_meta.json").relative_to(lib)))
    with versions.change(video, "重新识别前", extra) if video.get("id") else nullcontext():
        atomic_write_text(srt_path, cues_to_srt(cues))
        meta_full = {
            "method": method,
            "language": lang,
            "file": fname,
            "cues": len(cues),
            "created_at": now_iso(),
            **meta,
        }
        atomic_write_text(out_dir / "extract_meta.json", json.dumps(meta_full, ensure_ascii=False, indent=2))
        rel = str(srt_path.relative_to(lib)).replace("\\", "/")
        manifest = dict(video.get("manifest") or {})
        manifest.update({
            "source_subtitle": rel,
            "source_lang": lang,
            "source_kind": method,
            "extraction": meta_full,
        })
        manifest.pop("audio_check", None)
        manifest["warning"] = None
        manifest.update(versions.invalidate(video))
        for name in versions.TRANSLATION:
            (lib / "translation" / name).unlink(missing_ok=True)
        for key in ("translated_at", "translation_model", "translation_cues"):
            manifest.pop(key, None)
        db.execute(
            """UPDATE videos SET translated_srt=NULL, translated_ass=NULL, review_json=NULL, embedded_video=NULL,
               status='downloaded',error=NULL,source_subtitle=?, source_lang=?, source_subtitle_kind=?, manifest_json=?, updated_at=?
               WHERE video_id=?""",
            (rel, lang, method, json_dumps(manifest), now_iso(), video_id),
        )
    return rel


def extract_source(
    video_id: str,
    settings: dict[str, Any],
    *,
    method: str = "auto",
    progress_cb: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Extract a source subtitle file for a downloaded video."""
    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        raise ExtractError("视频不存在。")
    video = db.video_to_dict(row)
    lib = config.LIBRARY_DIR / video_id
    src_rel = video.get("source_video")
    if not src_rel or not (lib / src_rel).exists():
        raise ExtractError("还没有下载原视频，无法识别字幕。")
    video_path = lib / src_rel
    try:
        info = probe_media(video_path)
    except MediaError as exc:
        raise ExtractError(str(exc)) from exc
    duration = float(info.get("duration") or 0)

    ex = settings.get("extract", {})
    caps = extraction_capabilities(settings)

    def report(pct: float, msg: str) -> None:
        if progress_cb:
            try:
                progress_cb(max(0.0, min(100.0, pct)), msg)
            except Exception:
                pass

    method = (method or "auto").strip().lower()
    if method not in ("auto", "embedded", "ocr", "asr", "fusion"):
        raise ExtractError("未知的字幕识别方式。")

    plan: list[str] = []
    if method == "auto":
        if caps["embedded"]:
            plan.append("embedded")
        order = ["ocr", "asr"] if ex.get("prefer", "ocr_first") == "ocr_first" else ["asr", "ocr"]
        if ex.get("prefer") == "fusion" and caps.get("fusion"):
            order = ["fusion"]
        for m in order:
            if caps[m]:
                plan.append(m)
    else:
        plan = [method]
    if not plan:
        raise ExtractError("没有可用的字幕识别方式：请在「设置 → 字幕识别」开启内嵌字幕、画面字幕 OCR 或语音识别。")

    work = config.WORK_DIR / f"extract_{video_id}_{method}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    attempts: list[dict[str, Any]] = []
    span = 100.0 / len(plan)
    try:
        for pi, m in enumerate(plan):
            base = pi * span

            def sub_cb(pct: float, msg: str) -> None:
                report(base + span * max(0.0, min(100.0, pct)) / 100.0, msg)

            try:
                if m != "embedded" and "recognition_terms" not in settings:
                    settings = {**settings, "recognition_terms": knowledge.recognition_terms(video, settings)}
                if m == "fusion":
                    return _extract_fusion(video_id, lib, video, video_path, settings, duration, sub_cb)
                if m == "embedded":
                    sub_cb(5, "检查视频容器内嵌的字幕轨…")
                    cues, lang, meta = _extract_embedded(video_path, work)
                    meta["provider"] = "ffmpeg"
                elif m == "ocr":
                    if not ocr.ocr_available()[0]:
                        raise ExtractError("当前系统不支持画面字幕识别（需要 macOS Vision 框架）。")
                    sub_cb(2, "开始识别画面中的硬字幕…")
                    res = ocr.extract_hardcoded_subtitles(video_path, settings, progress_cb=sub_cb)
                    cues = _to_cues(res["cues"])
                    lang = _norm_lang(res.get("language"))
                    meta = {
                        "provider": res.get("engine"),
                        "band": res.get("band"),
                        "stats": res.get("stats"),
                        "cue_positions": [
                            {"index": c["index"], **(c.get("pos") or {})} for c in res["cues"] if c.get("pos")
                        ],
                    }
                else:  # asr
                    sub_cb(2, "开始语音识别…")
                    res = asr.transcribe_video(video_path, settings, progress_cb=sub_cb)
                    cues = _to_cues(res["cues"])
                    lang = _norm_lang(res.get("language"))
                    meta = {"provider": res.get("provider"), "model": res.get("model"), "stats": res.get("stats")}
                if not cues:
                    raise ExtractError("没有识别到任何字幕文本。")
                attempts.append({"method": m, "ok": True, "cues": len(cues)})
                rel = _save_extraction(video_id, lib, video, m, lang, cues, {"attempts": attempts, **meta})
                report(100, f"{METHOD_LABELS.get(m, m)}完成：{len(cues)} 条字幕。")
                return {
                    "method": m,
                    "language": lang,
                    "file": rel,
                    "cues": len(cues),
                    "meta": meta,
                    "attempts": attempts,
                    "duration": duration,
                }
            except (ExtractError, ocr.OCRError, asr.ASRError) as exc:
                msg = getattr(exc, "message", None) or str(exc)
                attempts.append({"method": m, "ok": False, "error": msg})
                if method != "auto":
                    raise ExtractError(msg) from exc
                report(base + span, f"{METHOD_LABELS.get(m, m)}未成功，尝试下一种方式…")
            except Exception as exc:  # unexpected: keep trying other methods in auto mode
                attempts.append({"method": m, "ok": False, "error": f"异常：{exc}"})
                if method != "auto":
                    raise ExtractError(f"{METHOD_LABELS.get(m, m)}失败：{exc}") from exc
        detail = "；".join(f"{METHOD_LABELS.get(a['method'], a['method'])}：{a.get('error', '')}" for a in attempts)
        raise ExtractError(f"未能获得字幕（{detail}）")
    finally:
        shutil.rmtree(work, ignore_errors=True)
