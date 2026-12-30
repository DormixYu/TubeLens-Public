"""Non-destructive local checks and two-layer subtitle alignment."""
from __future__ import annotations

import asyncio
import re
import subprocess
from difflib import SequenceMatcher
from pathlib import Path

from . import asr, config, knowledge
from .media import probe_media
from .subtitle import Cue, parse_subtitle_file

sampling = asyncio.Lock()


def similarity(a: str, b: str) -> float:
    def normalized(text: str) -> str:
        return re.sub(r"[\W_]+", "", text.casefold())[:320]

    left, right = normalized(a), normalized(b)
    if not left or not right:
        return 0
    if min(len(left), len(right)) >= 5 and (left in right or right in left):
        return 1
    return SequenceMatcher(None, left, right, autojunk=False).ratio()


def layers(picture: list[Cue], speech: list[Cue]) -> tuple[list[Cue], list[int]]:
    """Keep speech when overlapping picture text is substantially different."""
    ordered = sorted(picture, key=lambda c: c.start_ms)
    combined = list(ordered)
    overlays = set()
    first = 0
    for voice in sorted(speech, key=lambda c: c.start_ms):
        while first < len(ordered) and ordered[first].end_ms <= voice.start_ms:
            first += 1
        matches = []
        for j in range(first, len(ordered)):
            screen = ordered[j]
            if screen.start_ms >= voice.end_ms:
                break
            overlap = min(screen.end_ms, voice.end_ms) - max(screen.start_ms, voice.start_ms)
            if overlap >= min(200, (voice.end_ms - voice.start_ms) * 0.5):
                matches.append(screen)
        if matches:
            # A repeated dialogue caption and an unrelated label can coexist.
            identical = [m for m in matches if similarity(m.text, voice.text) >= 0.78]
            if identical:
                overlays.update(id(c) for c in matches if c not in identical)
                continue
            if similarity(voice.text, " ".join(m.text for m in matches)) >= 0.68:
                continue
        combined.append(voice)
        overlays.update(id(c) for c in matches)
    combined.sort(key=lambda c: (c.start_ms, c.end_ms))
    graphics = [i for i, c in enumerate(combined, 1) if id(c) in overlays]
    return [Cue(i, c.start_ms, c.end_ms, c.text) for i, c in enumerate(combined, 1)], graphics


def compare(cues: list[Cue], speech: list[dict]) -> list[dict]:
    findings = []
    for line in speech:
        start, end = line["start_ms"], line["end_ms"]
        nearby = [c for c in cues if c.start_ms < end + 3000 and c.end_ms > start - 3000]
        if not nearby:
            closest = min(cues, key=lambda c: abs(c.start_ms - start))
            findings.append({"id": closest.index, "reason": "附近缺少字幕", "heard": line["text"],
                             "start_ms": start, "end_ms": end})
            continue
        best = max(nearby, key=lambda c: (similarity(line["text"], c.text), -abs(c.start_ms - start)))
        ratio = similarity(line["text"], best.text)
        delta = best.start_ms - start
        overlap = [c for c in nearby if c.end_ms > start and c.start_ms < end]
        if ratio >= 0.75 and abs(delta) >= 600 and len(line["text"].strip()) >= 4:
            reason = f"字幕疑似比语音{'晚' if delta > 0 else '早'} {abs(delta) / 1000:.1f} 秒"
        elif not overlap:
            reason = "语音处可能缺字幕"
        elif max(ratio, similarity(line["text"], " ".join(c.text for c in overlap))) < 0.36:
            reason = "原文与听写差异较大"
            best = min(overlap, key=lambda c: abs(c.start_ms - start))
        else:
            continue
        findings.append({"id": best.index, "reason": reason, "heard": line["text"], "start_ms": start, "end_ms": end})
    return findings


async def check(video: dict, settings: dict) -> dict:
    lib = config.LIBRARY_DIR / video["video_id"]
    async with sampling:
        cues = parse_subtitle_file(lib / video["source_subtitle"], auto=video.get("source_subtitle_kind") == "auto")
        return await asyncio.to_thread(sample, video, lib / video["source_video"], cues, settings)


def sample(video: dict, path: Path, cues: list[Cue], settings: dict) -> dict:
    import numpy as np

    info = probe_media(path)
    duration = float(info.get("duration") or 0)
    if not info.get("has_audio") or duration <= 0 or not cues:
        raise ValueError("需要原始音轨和可用字幕。")
    windows = []
    pieces = []
    # Seek directly to dialogue near the beginning, middle and end.
    for fraction in (0.1, 0.5, 0.9):
        center = min(cues, key=lambda c: abs(c.start_ms - duration * fraction * 1000))
        start = max(0, min(duration - 16, center.start_ms / 1000 - 6))
        if windows and start < windows[-1][1] + 16:
            continue
        proc = subprocess.run([
            config.get_ffmpeg_bin(), "-v", "error", "-nostdin", "-ss", str(start), "-i", str(path),
            "-t", "16", "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1",
        ], capture_output=True, timeout=60, check=True)
        chunk = np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32) / 32768
        if not chunk.size:
            continue
        windows.append((sum(len(p) for p in pieces) // 16, start, len(chunk) // 16))
        pieces.extend([chunk, np.zeros(32000, dtype=np.float32)])
    if not windows:
        raise ValueError("抽样片段中没有音频。")
    audio = np.concatenate(pieces)
    local = {**settings, "recognition_terms": knowledge.recognition_terms(video, settings)}
    result = asr._transcribe_local(path, local, len(audio) / 16000, samples=audio)
    speech = []
    for line in result["cues"]:
        for offset, start, size in windows:
            if offset <= line["start_ms"] < offset + size:
                shift = round(start * 1000) - offset
                speech.append({**line, "start_ms": line["start_ms"] + shift,
                               "end_ms": min(offset + size, line["end_ms"]) + shift})
                break
    return {"windows": len(windows), "lines": len(speech), "language": result["language"],
            "findings": compare(cues, speech)}
