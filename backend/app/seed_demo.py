"""Create a clearly-labelled synthetic demo sample in the library.

The demo showcases the full workflow (original video, uploader subtitles,
thumbnail, metadata, translated subtitles, content-aware review report and a
burned-in final video) without requiring YouTube cookies or a model API key.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import config, db
from .media import burn_subtitles, probe_media
from .reviewer import _build_report_markdown
from .subtitle import (
    Cue,
    check_programmatic,
    cues_to_ass,
    cues_to_srt,
    cues_to_vtt,
    format_srt_time,
    parse_srt,
    reflow_text,
)
from .utils import atomic_write_text, format_duration, json_dumps, now_iso, slugify_title

DEMO_ID = "demo-bioluminescence"
DEMO_TITLE = "Why the Ocean Glows in the Dark"
DEMO_CHANNEL = "Deep Blue Lab"
DEMO_URL = "https://example.com/tubelens/demo/bioluminescence"
DEMO_DURATION = 21.0
DEMO_UPLOAD_DATE = "20261201"

SOURCE_EN = """1
00:00:00,800 --> 00:00:04,800
Bioluminescence is one of nature's strangest tricks.

2
00:00:05,200 --> 00:00:09,400
In the deep ocean, where sunlight never reaches, more than 75% of animals make their own light.

3
00:00:09,800 --> 00:00:13,200
But making light is expensive, so why do they do it?

4
00:00:13,600 --> 00:00:17,200
Scientists now think this living light could help us map the brain.

5
00:00:17,600 --> 00:00:20,600
Nature, it turns out, invented the flashlight long before we did.
"""

SOURCE_ES = """1
00:00:00,800 --> 00:00:04,800
La bioluminiscencia es uno de los trucos más extraños de la naturaleza.

2
00:00:05,200 --> 00:00:09,400
En las profundidades del océano, donde nunca llega la luz del sol, más del 75% de los animales producen su propia luz.

3
00:00:09,800 --> 00:00:13,200
Pero producir luz es costoso, así que ¿por qué lo hacen?

4
00:00:13,600 --> 00:00:17,200
Los científicos ahora creen que esta luz viva podría ayudarnos a mapear el cerebro.

5
00:00:17,600 --> 00:00:20,600
Resulta que la naturaleza inventó la linterna mucho antes que nosotros.
"""

INITIAL_TRANSLATIONS = {
    1: "生物发光，是自然界最奇妙的把戏之一。",
    2: "在阳光永远照不到的深海里，只有 75% 的动物会自己发光。",
    3: "但制造光是很昂贵的，那么它们为什么要这样做？",
    4: "科学家认为，这种生物光\n或许能帮我们绘制大脑地图。",
    5: "原来，大自然早在很久以前就发明了手电筒，比我们早得多。",
}

FINAL_TRANSLATIONS = {
    1: "生物发光，是自然界最奇妙的把戏之一。",
    2: "在阳光永远照不到的深海里，\n超过 75% 的动物都能自己发光。",
    3: "但发光代价高昂，\n它们为何还要这么做？",
    4: "科学家认为，这种生物光\n或许能帮我们绘制大脑地图。",
    5: "原来，大自然比我们更早\n发明了手电筒。",
}

SUBTITLE_CFG = {
    "max_chars_per_line": 18,
    "max_lines": 2,
    "max_cps": 9.0,
    "min_duration": 0.8,
    "font_size": 52,
}

ANALYSIS = {
    "summary": "这段短片解释深海生物发光的普遍性与代价：在阳光无法抵达的深海，超过 75% 的动物能自己发光；发光耗能高昂，却是生存策略；科学家正尝试借助这种“生物光”绘制大脑地图。结尾以“大自然早就发明了手电筒”收束，带一点俏皮的科普趣味。",
    "topics": ["生物发光", "深海生态", "神经科学", "科普"],
    "tone": "冷静、清晰、略带好奇心的科普旁白",
    "domain": "生命科学 / 海洋科普",
    "glossary": [
        {"source": "bioluminescence", "target": "生物发光", "note": "核心术语，全文统一"},
        {"source": "living light", "target": "生物光", "note": "指生物自身发出的光，比“活的光”自然"},
        {"source": "make their own light", "target": "自己发光", "note": "口语化处理，避免直译为“制造自己的光”"},
        {"source": "map the brain", "target": "绘制大脑地图", "note": "神经科学常用表达，保留比喻"},
        {"source": "flashlight", "target": "手电筒", "note": "结尾比喻，保留俏皮语气"},
    ],
    "translation_notes": "注意 more than 75% 表示“超过 75%”，不要误译为“只有 75%”；设问句用自然的中文口语，避免“那么它们为什么要这样做”的翻译腔；结尾 flashlight 的比喻要保留轻松、俏皮的感觉。",
    "speaker_notes": "单一旁白，面向普通观众的科普讲解。",
}

DESCRIPTION = """A short explainer on why so many deep-sea creatures glow — and how their living light is helping scientists map the brain.

This is a synthetic demo clip generated locally by TubeLens to showcase the download → translate → review → burn-in workflow. No real YouTube video is included."""


def _set_marker() -> None:
    db.execute(
        "INSERT INTO settings(key, value) VALUES('demo_seeded', '1') "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
    )


def _make_source_video(out_path: Path, work: Path) -> None:
    ffmpeg = config.get_ffmpeg_bin()
    font_file, _ = config.get_font()
    if font_file is None:
        raise RuntimeError("缺少内置中文字体，无法生成演示视频")
    shutil.copyfile(font_file, work / "font.otf")
    filters = (
        "[0:v]noise=alls=5:allf=t+u,vignette=PI/4.5,"
        "drawtext=fontfile=font.otf:text='WHY THE OCEAN GLOWS':fontsize=68:fontcolor=white@0.94:x=76:y=118:enable='between(t,0.5,5.6)',"
        "drawtext=fontfile=font.otf:text='A SHORT EXPLAINER ON BIOLUMINESCENCE':fontsize=22:fontcolor=0x9fd8d3@0.9:x=80:y=206:enable='between(t,0.9,5.6)',"
        "drawtext=fontfile=font.otf:text='01  LIVING LIGHT':fontsize=44:fontcolor=white@0.9:x=80:y=120:enable='between(t,6.0,9.3)',"
        "drawtext=fontfile=font.otf:text='02  THE COST OF LIGHT':fontsize=44:fontcolor=white@0.9:x=80:y=120:enable='between(t,9.7,13.1)',"
        "drawtext=fontfile=font.otf:text='03  MAPPING THE BRAIN':fontsize=44:fontcolor=white@0.9:x=80:y=120:enable='between(t,13.5,17.2)',"
        "drawtext=fontfile=font.otf:text='NATURE INVENTED IT FIRST':fontsize=48:fontcolor=white@0.92:x=80:y=120:enable='between(t,17.6,20.5)'[v];"
        "[1:a]volume=0.055[a1];[2:a]volume=0.04[a2];[3:a]volume=0.035[a3];[4:a]volume=0.022[a4];"
        "[a1][a2][a3][a4]amix=inputs=4:duration=longest,lowpass=f=800,afade=t=in:d=2.2,afade=t=out:st=18.2:d=2.8[a]"
    )
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "gradients=s=1280x720:c0=0x03141f:c1=0x0b3a4a:c2=0x177a76:nb_colors=3:d=21:speed=0.012",
        "-f", "lavfi", "-i", "sine=frequency=110:duration=21",
        "-f", "lavfi", "-i", "sine=frequency=164.81:duration=21",
        "-f", "lavfi", "-i", "sine=frequency=220:duration=21",
        "-f", "lavfi", "-i", "sine=frequency=329.63:duration=21",
        "-filter_complex", filters,
        "-map", "[v]", "-map", "[a]", "-t", "21",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
        str(out_path),
    ]
    proc = subprocess.run(cmd, cwd=str(work), capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not out_path.exists():
        raise RuntimeError(f"生成演示视频失败：{(proc.stderr or '')[-400:]}")


def _build_review(source_cues: list[Cue], zh_cues: list[Cue]) -> dict[str, Any]:
    _, stats = check_programmatic(source_cues, zh_cues, SUBTITLE_CFG)
    before2 = reflow_text(INITIAL_TRANSLATIONS[2], 18, 2)
    before3 = reflow_text(INITIAL_TRANSLATIONS[3], 18, 2)
    before5 = reflow_text(INITIAL_TRANSLATIONS[5], 18, 2)
    issues = [
        {
            "id": 1, "cue_id": 2, "start": format_srt_time(source_cues[1].start_ms), "end": format_srt_time(source_cues[1].end_ms),
            "category": "accuracy", "severity": "major",
            "problem": "原文 more than 75% 表示“超过 75%”，初稿误译为“只有 75%”，数量关系相反。",
            "source": source_cues[1].text, "before": before2, "after": FINAL_TRANSLATIONS[2],
            "suggestion": FINAL_TRANSLATIONS[2], "status": "fixed", "origin": "llm",
        },
        {
            "id": 2, "cue_id": 3, "start": format_srt_time(source_cues[2].start_ms), "end": format_srt_time(source_cues[2].end_ms),
            "category": "chinese", "severity": "minor",
            "problem": "“制造光是很昂贵的，那么……为什么要这样做”带有英文语序与翻译腔，不够自然。",
            "source": source_cues[2].text, "before": before3, "after": FINAL_TRANSLATIONS[3],
            "suggestion": FINAL_TRANSLATIONS[3], "status": "fixed", "origin": "llm",
        },
        {
            "id": 3, "cue_id": 5, "start": format_srt_time(source_cues[4].start_ms), "end": format_srt_time(source_cues[4].end_ms),
            "category": "readability", "severity": "minor",
            "problem": "收束句偏长且“很久以前 / 早得多”语义重复，作为结尾不够利落，断行后可读性更好。",
            "source": source_cues[4].text, "before": before5, "after": FINAL_TRANSLATIONS[5],
            "suggestion": FINAL_TRANSLATIONS[5], "status": "fixed", "origin": "llm",
        },
    ]
    issue_map = {2: [1], 3: [2], 5: [3]}
    total_cues = len(zh_cues)
    summary = (
        f"已基于全片内容审校 {total_cues} 条字幕：发现并自动修订 3 处问题（准确性 1 处、中文表达 1 处、易读性 1 处），"
        "保留 0 处提示。终稿综合得分 97 分，达到交付标准。"
    )
    review = {
        "version": 1,
        "reviewed_at": now_iso(),
        "video": {
            "video_id": DEMO_ID, "title": DEMO_TITLE, "channel": DEMO_CHANNEL,
            "duration": DEMO_DURATION, "duration_label": format_duration(DEMO_DURATION),
            "url": DEMO_URL, "topic_name": "科学科普与宇宙",
        },
        "source": {"language": "en", "kind": "manual", "file": "source/subtitles/manual/video.en.srt"},
        "model": "演示样片 · 脚本化示例",
        "content_brief": ANALYSIS,
        "summary": summary,
        "overall_score": 97,
        "passed": True,
        "scores": {"timeline": 100, "accuracy": 94, "readability": 98, "chinese": 98},
        "stats": {
            "cues": total_cues, "llm_issues_found": 3, "llm_issues_fixed": 3, "llm_issues_open": 0,
            "programmatic_open": 0, "programmatic_fixed": 0, "issues_total": 3, "issues_fixed": 3,
            "issues_open": 0, "review_batches": 1,
        },
        "issues": issues,
        "checks": {
            "timeline": {
                "cues": total_cues, "timing_mismatch": stats["timing_mismatch"],
                "overlaps": stats["overlaps"], "short_cues": stats["short_cues"],
                "min_duration_s": SUBTITLE_CFG["min_duration"],
            },
            "readability": {
                "max_cps": stats["max_cps_actual"], "cps_limit": SUBTITLE_CFG["max_cps"],
                "long_lines": stats["long_lines"], "too_many_lines": stats["too_many_lines"],
                "max_line_chars": stats["max_line_chars"], "line_limit": SUBTITLE_CFG["max_chars_per_line"],
                "max_lines": SUBTITLE_CFG["max_lines"], "avg_chars_per_line": stats["avg_chars_per_line"],
            },
            "simplified": {"traditional_cues": stats["traditional_cues"]},
            "numbers": {"missing_numbers": stats["missing_numbers"]},
        },
        "cues": [
            {
                "id": c.index, "start_ms": c.start_ms, "end_ms": c.end_ms,
                "start": format_srt_time(c.start_ms), "end": format_srt_time(c.end_ms),
                "source": source_cues[i].text, "translation": c.text,
                "issue_ids": issue_map.get(c.index, []),
            }
            for i, c in enumerate(zh_cues)
        ],
        "limitations": (
            "审校基于上传字幕/自动字幕文本、视频标题与简介以及全片上下文，由语言模型逐条比对修订；"
            "时间轴、行宽、阅读速度（CPS）、简体字形与数字保留由程序规则校验。"
            "未进行音频语音识别（ASR）复核；若源字幕本身与语音不一致，或源时间轴存在重叠，需结合原片人工确认。"
            "本样片为演示数据，由脚本化示例流程生成。"
        ),
    }
    return review


def seed_demo() -> str:
    """Create the demo sample if missing. Returns the video_id."""
    existing = db.query_one("SELECT video_id FROM videos WHERE video_id = ?", (DEMO_ID,))
    if existing:
        return DEMO_ID
    lib = config.LIBRARY_DIR / DEMO_ID
    if lib.exists():
        shutil.rmtree(lib, ignore_errors=True)
    source_dir = lib / "source"
    manual_dir = source_dir / "subtitles" / "manual"
    auto_dir = source_dir / "subtitles" / "auto"
    trans_dir = lib / "translation"
    out_dir = lib / "output"
    for d in (manual_dir, auto_dir, trans_dir, out_dir):
        d.mkdir(parents=True, exist_ok=True)

    work = Path(tempfile.mkdtemp(prefix="tubelens_demo_"))
    try:
        source_video = source_dir / "video.mp4"
        _make_source_video(source_video, work)
        info = probe_media(source_video)
        width, height = info.get("width") or 1280, info.get("height") or 720

        # Uploader-provided subtitles (English + Spanish).
        atomic_write_text(manual_dir / "video.en.srt", SOURCE_EN)
        atomic_write_text(manual_dir / "video.es.srt", SOURCE_ES)
        source_cues = parse_srt(SOURCE_EN)
        zh_cues = [
            Cue(index=c.index, start_ms=c.start_ms, end_ms=c.end_ms, text=FINAL_TRANSLATIONS[c.index])
            for c in source_cues
        ]

        # Thumbnail from a representative frame.
        from .media import extract_frame

        thumb_path = source_dir / "video.jpg"
        extract_frame(source_video, 2.2, thumb_path)

        # Metadata files matching yt-dlp's output conventions.
        info_json = {
            "id": DEMO_ID, "title": DEMO_TITLE, "channel": DEMO_CHANNEL, "uploader": DEMO_CHANNEL,
            "channel_id": "UCdemoDeepBlueLab", "duration": info.get("duration") or DEMO_DURATION,
            "upload_date": DEMO_UPLOAD_DATE, "view_count": 184000, "webpage_url": DEMO_URL,
            "description": DESCRIPTION, "language": "en",
            "subtitles": {"en": [{"ext": "srt"}], "es": [{"ext": "srt"}]},
            "automatic_captions": {},
            "is_demo": True,
            "formats": [{"format_id": "demo", "ext": "mp4", "width": width, "height": height}],
        }
        atomic_write_text(source_dir / "video.info.json", json.dumps(info_json, ensure_ascii=False, indent=2))
        atomic_write_text(source_dir / "video.description", DESCRIPTION + "\n")

        # Translation files.
        zh_srt = cues_to_srt(zh_cues)
        _, font_name = config.get_font()
        zh_ass = cues_to_ass(zh_cues, font_name=font_name, font_size=SUBTITLE_CFG["font_size"], video_width=width, video_height=height)
        zh_vtt = cues_to_vtt(zh_cues)
        atomic_write_text(trans_dir / "zh-Hans.srt", zh_srt)
        atomic_write_text(trans_dir / "zh-Hans.ass", zh_ass)
        atomic_write_text(trans_dir / "zh-Hans.vtt", zh_vtt)

        review = _build_review(source_cues, zh_cues)
        review_md = _build_report_markdown(review)
        atomic_write_text(trans_dir / "review.json", json.dumps(review, ensure_ascii=False, indent=2))
        atomic_write_text(trans_dir / "review_report.md", review_md)
        meta = {
            "model": "演示样片 · 脚本化示例",
            "translated_at": now_iso(),
            "chunk_count": 1,
            "is_demo": True,
            "source": {"file": "source/subtitles/manual/video.en.srt", "language": "en", "kind": "manual", "cues": len(source_cues)},
            "analysis": ANALYSIS,
            "raw_translations": {str(k): reflow_text(v, 18, 2) for k, v in INITIAL_TRANSLATIONS.items()},
        }
        atomic_write_text(trans_dir / "translation_meta.json", json.dumps(meta, ensure_ascii=False, indent=2))

        # Burn-in final video.
        slug = slugify_title(DEMO_TITLE, 44)
        out_rel = f"output/{slug}_{DEMO_ID}_zh-Hans.mp4"
        burn = burn_subtitles(
            source_video, trans_dir / "zh-Hans.ass", lib / out_rel,
            duration=info.get("duration") or DEMO_DURATION, quality="original",
            preset="veryfast", crf=20, source_info=info,
        )

        ts = now_iso()
        manifest = {
            "video_id": DEMO_ID, "title": DEMO_TITLE, "channel": DEMO_CHANNEL,
            "duration": info.get("duration") or DEMO_DURATION, "upload_date": DEMO_UPLOAD_DATE,
            "source_video": "source/video.mp4", "merge_format": "mp4",
            "source_subtitle": "source/subtitles/manual/video.en.srt", "source_lang": "en",
            "source_kind": "manual",
            "manual_subtitles": ["source/subtitles/manual/video.en.srt", "source/subtitles/manual/video.es.srt"],
            "auto_subtitles": [], "thumbnail": "source/video.jpg",
            "description_file": "source/video.description", "info_json": "source/video.info.json",
            "downloaded_at": ts, "yt_dlp_version": config.ytdlp_version(),
            "is_demo": True, "warning": None, "embedded_video": out_rel,
            "burn_checks": burn["checks"], "burned_at": ts,
            "translation_model": "演示样片 · 脚本化示例", "translation_cues": len(zh_cues),
            "review_model": "演示样片 · 脚本化示例", "review_score": 97, "review_passed": True,
            "reviewed_at": review["reviewed_at"],
        }
        atomic_write_text(lib / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))

        db.execute(
            """INSERT INTO videos(video_id, topic_id, topic_name, title, channel, channel_id, duration, view_count,
               thumbnail_url, local_thumbnail, description, upload_date, url, status, source_video, source_lang,
               source_subtitle, source_subtitle_kind, subtitle_files, translated_srt, translated_ass, embedded_video,
               review_json, error, manifest_json, is_demo, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                DEMO_ID, None, "科学科普与宇宙", DEMO_TITLE, DEMO_CHANNEL, "UCdemoDeepBlueLab",
                info.get("duration") or DEMO_DURATION, 184000, None, "source/video.jpg", DESCRIPTION,
                DEMO_UPLOAD_DATE, DEMO_URL, "ready", "source/video.mp4", "en",
                "source/subtitles/manual/video.en.srt", "manual",
                json_dumps(["source/subtitles/manual/video.en.srt", "source/subtitles/manual/video.es.srt"]),
                "translation/zh-Hans.srt", "translation/zh-Hans.ass", out_rel,
                json.dumps(review, ensure_ascii=False), None, json_dumps(manifest), 1, ts, ts,
            ),
        )
        return DEMO_ID
    finally:
        shutil.rmtree(work, ignore_errors=True)


def seed_demo_if_needed() -> None:
    if os.environ.get("TUBELENS_SEED_DEMO", "1") == "0":
        return
    try:
        marker = db.query_one("SELECT value FROM settings WHERE key='demo_seeded'")
        if marker:
            return
        row = db.query_one("SELECT COUNT(*) AS n FROM videos")
        if row and int(row["n"]) > 0:
            _set_marker()
            return
        seed_demo()
        _set_marker()
    except Exception:
        import logging

        logging.getLogger("tubelens").exception("演示样片生成失败（不影响正常使用）")
