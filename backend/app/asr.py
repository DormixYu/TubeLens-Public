"""Speech recognition (ASR) for videos without usable subtitles.

Two providers are supported:
- local: faster-whisper (CTranslate2), runs on CPU, downloads the model once.
- api: any OpenAI-compatible ``/audio/transcriptions`` endpoint (e.g. Whisper
  API, Groq, SiliconFlow) with verbose_json segment timestamps.

Both return timed cues ready to be translated and reviewed like any other
source subtitle.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx

from . import config
from .media import probe_media
from .settings_store import asr_api_configured


class ASRError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def local_available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def asr_capabilities(settings: dict[str, Any]) -> dict[str, Any]:
    return {
        "local": local_available(),
        "api": asr_api_configured(settings),
    }


_SENT_END_RE = re.compile(r"(?<=[.!?。！？])\s+")


def _split_long_segment(start: float, end: float, text: str, max_chars: int = 48, max_dur: float = 7.0) -> list[tuple[float, float, str]]:
    """Split an over-long ASR segment at sentence boundaries, proportionally in time."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return []
    if len(text) <= max_chars and (end - start) <= max_dur:
        return [(start, end, text)]
    parts = [p.strip() for p in _SENT_END_RE.split(text) if p.strip()]
    if len(parts) <= 1 and len(text) > max_chars:
        # split on commas / spaces near the middle
        chunks: list[str] = []
        cur = ""
        for tok in re.split(r"(?<=[,，、;；])\s*|\s+", text):
            if not tok:
                continue
            cand = (cur + " " + tok).strip() if cur and not re.search(r"[,，、;；]$", cur) else (cur + tok)
            if cur and len(cand) > max_chars:
                chunks.append(cur.strip())
                cur = tok
            else:
                cur = cand
        if cur.strip():
            chunks.append(cur.strip())
        parts = chunks or [text]
    total_len = sum(max(1, len(p)) for p in parts)
    out: list[tuple[float, float, str]] = []
    t = start
    span = max(0.05, end - start)
    for p in parts:
        seg_dur = span * max(1, len(p)) / total_len
        out.append((t, t + seg_dur, p))
        t += seg_dur
    return out


def _segments_to_cues(segments: list[dict[str, Any]], offset: float = 0.0) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    for seg in segments:
        try:
            start = float(seg.get("start") or 0) + offset
            end = float(seg.get("end") or 0) + offset
        except Exception:
            continue
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        if end <= start:
            end = start + 0.8
        for s, e, t in _split_long_segment(start, end, text):
            cues.append({"start_ms": int(round(s * 1000)), "end_ms": int(round(e * 1000)), "text": t})
    # Sort, drop overlaps, renumber.
    cues.sort(key=lambda c: (c["start_ms"], c["end_ms"]))
    cleaned: list[dict[str, Any]] = []
    for c in cues:
        if cleaned and c["start_ms"] < cleaned[-1]["end_ms"]:
            if c["start_ms"] < cleaned[-1]["start_ms"] + 80:
                continue
            c["start_ms"] = cleaned[-1]["end_ms"]
        if c["end_ms"] - c["start_ms"] < 80:
            continue
        cleaned.append(c)
    for i, c in enumerate(cleaned):
        c["index"] = i + 1
    return cleaned


def _progress(progress_cb: Callable[[float, str], None] | None, pct: float, msg: str) -> None:
    if progress_cb:
        try:
            progress_cb(max(0.0, min(100.0, pct)), msg)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Local faster-whisper
# ---------------------------------------------------------------------------

def _load_audio_16k(video_path: Path) -> Any:
    """Decode any video/audio file to a 16 kHz mono float32 numpy array via ffmpeg.

    Passing an array (instead of a path) avoids faster-whisper's PyAV decoder,
    whose API changes frequently between releases.
    """
    import wave

    import numpy as np  # type: ignore

    ffmpeg = config.get_ffmpeg_bin()
    work = config.WORK_DIR / f"asr_local_{uuid.uuid4().hex[:10]}"
    work.mkdir(parents=True, exist_ok=True)
    wav_path = work / "audio.wav"
    try:
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-nostdin", "-loglevel", "error",
            "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        if proc.returncode != 0 or not wav_path.exists():
            raise RuntimeError((proc.stderr or "ffmpeg 转换音频失败")[-200:])
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
        data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        return data
    finally:
        shutil.rmtree(work, ignore_errors=True)

def _transcribe_local(video_path: Path, settings: dict[str, Any], duration: float, progress_cb=None, *, samples=None) -> dict[str, Any]:
    if not local_available():
        raise ASRError("未安装本地语音识别组件 faster-whisper。请在项目虚拟环境中执行：uv pip install faster-whisper，或在设置中改用语音识别 API。")
    from faster_whisper import WhisperModel  # type: ignore

    ex = settings.get("extract", {})
    model_name = str(ex.get("asr_model") or "small")
    lang_setting = str(ex.get("asr_language") or "auto")
    language = None if lang_setting == "auto" else lang_setting
    models_root = config.MODELS_DIR / "whisper"
    models_root.mkdir(parents=True, exist_ok=True)
    endpoint = os.environ.get("TUBELENS_HF_ENDPOINT") or os.environ.get("HF_ENDPOINT")
    if endpoint:
        os.environ["HF_ENDPOINT"] = endpoint

    _progress(progress_cb, 3, f"加载本地语音识别模型 whisper-{model_name}（首次使用会自动下载）…")
    try:
        model = WhisperModel(
            model_name,
            device="cpu",
            compute_type="int8",
            download_root=str(models_root),
            cpu_threads=max(2, min(8, os.cpu_count() or 4)),
        )
    except Exception as exc:
        raise ASRError(
            f"加载本地语音识别模型失败：{str(exc)[:200]}。"
            "首次使用需要从 Hugging Face 下载模型（可设置环境变量 HF_ENDPOINT=https://hf-mirror.com 走镜像），"
            "或在设置中改用语音识别 API。"
        ) from exc

    _progress(progress_cb, 8, "正在识别语音并切分时间轴…")
    try:
        audio = samples if samples is not None else _load_audio_16k(video_path)
    except Exception as exc:
        raise ASRError(f"提取音频失败：{str(exc)[:200]}") from exc
    try:
        segments_iter, info = model.transcribe(
            audio,
            hotwords=" ".join(settings.get("recognition_terms") or []) or None,
            language=language,
            beam_size=5,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 400},
            condition_on_previous_text=False,
            word_timestamps=False,
        )
    except Exception as exc:
        raise ASRError(f"语音识别失败：{str(exc)[:200]}") from exc

    detected = getattr(info, "language", None) or language or "unknown"
    duration = duration or float(getattr(info, "duration", 0) or 0) or 0.0
    segments: list[dict[str, Any]] = []
    for seg in segments_iter:
        segments.append({"start": float(seg.start), "end": float(seg.end), "text": str(seg.text or "")})
        if duration > 0:
            pct = 10 + 82 * min(1.0, float(seg.end) / duration)
            _progress(progress_cb, pct, f"语音识别中… 已到 {int(seg.end // 60)}:{int(seg.end % 60):02d}")

    cues = _segments_to_cues(segments)
    return {
        "cues": cues,
        "language": str(detected),
        "provider": "local",
        "model": f"faster-whisper/{model_name}",
        "stats": {"segments": len(segments), "cues": len(cues)},
    }


# ---------------------------------------------------------------------------
# OpenAI-compatible transcription API
# ---------------------------------------------------------------------------

def _extract_audio_chunks(video_path: Path, work: Path, chunk_seconds: int = 1200) -> list[tuple[Path, float]]:
    ffmpeg = config.get_ffmpeg_bin()
    out = work / "audio.m4a"
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-nostdin", "-loglevel", "error",
        "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "48k",
        str(out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    if proc.returncode != 0 or not out.exists():
        raise ASRError(f"提取音频失败：{(proc.stderr or '')[-300:]}")
    size_mb = out.stat().st_size / 1024 / 1024
    if size_mb <= 22:
        return [(out, 0.0)]
    # Split into chunks so each upload stays under typical 25 MB limits.
    info = probe_media(out)
    duration = float(info.get("duration") or 0)
    chunks: list[tuple[Path, float]] = []
    start = 0.0
    idx = 0
    while start < duration:
        part = work / f"part_{idx:02d}.m4a"
        cmd = [
            ffmpeg, "-y", "-hide_banner", "-nostdin", "-loglevel", "error",
            "-ss", f"{start:.3f}", "-t", str(chunk_seconds), "-i", str(out),
            "-c:a", "copy", str(part),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not part.is_file() or not part.stat().st_size:
            raise ASRError(f"音频第 {idx + 1} 段切分失败（从 {start:g} 秒开始）：{(proc.stderr or '')[-300:]}")
        chunks.append((part, start))
        start += chunk_seconds
        idx += 1
    if not chunks:
        return [(out, 0.0)]
    return chunks


def _transcribe_api(video_path: Path, settings: dict[str, Any], duration: float, progress_cb=None) -> dict[str, Any]:
    if not asr_api_configured(settings):
        raise ASRError("尚未配置语音识别 API：请在「设置 → 字幕识别」填写 ASR 接口地址、模型与 API Key，或安装本地 faster-whisper。")
    ex = settings.get("extract", {})
    base_url = str(ex.get("asr_api_base_url") or "").rstrip("/")
    api_key = str(ex.get("asr_api_key") or "")
    model = str(ex.get("asr_api_model") or "whisper-1")
    lang_setting = str(ex.get("asr_language") or "auto")
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    work = config.WORK_DIR / f"asr_{uuid.uuid4().hex[:10]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        _progress(progress_cb, 4, "正在提取音频轨，准备上传识别…")
        chunks = _extract_audio_chunks(video_path, work)
        all_segments: list[dict[str, Any]] = []
        detected_lang = "unknown"
        for ci, (path, offset) in enumerate(chunks):
            _progress(progress_cb, 8 + 84 * ci / max(1, len(chunks)), f"上传音频并识别语音（{ci + 1}/{len(chunks)}）…")
            data: dict[str, Any] = {
                "model": model,
                "response_format": "verbose_json",
                "timestamp_granularities[]": "segment",
            }
            if lang_setting != "auto":
                data["language"] = lang_setting
            try:
                with path.open("rb") as fh, httpx.Client(timeout=900, follow_redirects=True) as client:
                    files = {"file": (path.name, fh, "audio/mp4")}
                    resp = client.post(f"{base_url}/audio/transcriptions", headers=headers, data=data, files=files)
            except Exception as exc:
                raise ASRError(f"语音识别 API 请求失败：{str(exc)[:200]}") from exc
            if resp.status_code >= 400:
                body = resp.text[:300]
                if resp.status_code in (401, 403):
                    raise ASRError(f"语音识别 API 鉴权失败（HTTP {resp.status_code}）：请检查 API Key。")
                raise ASRError(f"语音识别 API 返回错误（HTTP {resp.status_code}）：{body}")
            try:
                payload = resp.json()
            except Exception:
                raise ASRError("语音识别 API 返回的不是 JSON，无法解析时间戳。")
            if isinstance(payload.get("language"), str) and payload["language"]:
                detected_lang = payload["language"]
            segs = payload.get("segments")
            if not isinstance(segs, list) or not segs:
                text = str(payload.get("text") or "").strip()
                if not text:
                    raise ASRError("语音识别 API 没有返回任何文字。")
                raise ASRError("语音识别 API 未返回分段时间戳（需要 verbose_json 与 segment 粒度），无法生成字幕时间轴。请更换支持时间戳的接口。")
            for s in segs:
                if not isinstance(s, dict):
                    continue
                all_segments.append({"start": float(s.get("start") or 0) + offset, "end": float(s.get("end") or 0) + offset, "text": str(s.get("text") or "")})
            _progress(progress_cb, 8 + 84 * (ci + 1) / max(1, len(chunks)), f"已完成第 {ci + 1}/{len(chunks)} 段语音识别…")
        cues = _segments_to_cues(all_segments)
        return {
            "cues": cues,
            "language": detected_lang,
            "provider": "api",
            "model": model,
            "stats": {"segments": len(all_segments), "cues": len(cues), "chunks": len(chunks)},
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def transcribe_video(
    video_path: Path,
    settings: dict[str, Any],
    *,
    progress_cb: Callable[[float, str], None] | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    """Run ASR and return {cues, language, provider, model, stats}."""
    ex = settings.get("extract", {})
    wanted = provider or str(ex.get("asr_provider") or "auto")
    info = probe_media(video_path)
    duration = float(info.get("duration") or 0)
    if not info.get("has_audio"):
        raise ASRError("该视频没有音轨，无法进行语音识别。")

    if wanted == "local":
        return _transcribe_local(video_path, settings, duration, progress_cb)
    if wanted == "api":
        return _transcribe_api(video_path, settings, duration, progress_cb)
    # auto: prefer local when installed, otherwise API when configured.
    if local_available():
        return _transcribe_local(video_path, settings, duration, progress_cb)
    if asr_api_configured(settings):
        return _transcribe_api(video_path, settings, duration, progress_cb)
    raise ASRError(
        "语音识别不可用：未安装本地 faster-whisper，也没有配置语音识别 API。"
        "请到「设置 → 字幕识别」配置，或在虚拟环境中执行 uv pip install faster-whisper。"
    )
