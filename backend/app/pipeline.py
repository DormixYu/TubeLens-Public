"""Job execution logic: download, translate, review and burn-in."""
from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any, Callable

from . import config, db, extractor, knowledge, quality, versions
from .downloader import DownloadError, download_video
from .exporter import update_manifest
from .llm import LLMClient, LLMError
from .media import BurnSpaceError, MediaError, burn_subtitles, probe_media
from .reviewer import render_srt_and_ass, review_subtitles
from .settings_store import get_settings, is_llm_configured
from .subtitle import (
    Cue,
    align_source_to_translation,
    clamp_rolling_timings,
    cues_to_vtt,
    extend_cue_durations,
    minimize_punctuation,
    parse_subtitle_file,
)
from .translator import analyze_content, translate_subtitles
from .utils import atomic_write_text, now_iso, slugify_title


class PipelineError(Exception):
    pass


def _video(video_id: str) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        raise PipelineError("视频不存在。")
    return db.video_to_dict(row)


def _topic_brief(video: dict[str, Any]) -> str:
    tid = video.get("topic_id")
    if tid:
        row = db.query_one("SELECT brief FROM topics WHERE id = ?", (tid,))
        if row and row["brief"]:
            return row["brief"]
    return ""


def _probe_dims(video: dict[str, Any]) -> tuple[int | None, int | None]:
    rel = video.get("source_video")
    if not rel:
        return None, None
    path = config.LIBRARY_DIR / video["video_id"] / rel
    if not path.exists():
        return None, None
    try:
        info = probe_media(path)
        return info.get("width"), info.get("height")
    except Exception:
        return None, None


def _output_dims(width: int | None, height: int | None, quality: str) -> tuple[int | None, int | None]:
    """Resolution the burned film will have (mirrors the ffmpeg scale filter)."""
    if not width or not height:
        return width, height
    target = {"1080p": 1080, "720p": 720}.get((quality or "original").strip().lower())
    if target and height > target:
        scale = target / height
        return max(2, int(round(width * scale / 2) * 2)), target
    return width, height


def _burn_layout(video: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any] | None:
    """ASS placement for OCR-sourced subtitles (Chinese above or covering the original)."""
    if video.get("source_subtitle_kind") not in ("ocr", "fusion"):
        return None
    ext = (video.get("manifest") or {}).get("extraction") or {}
    band = ext.get("band") or {}
    if not band:
        return None
    return {
        "placement": settings.get("extract", {}).get("ocr_placement", "above"),
        "band_top": band.get("top"),
        "band_bottom": band.get("bottom"),
    }


async def execute_download(job: dict[str, Any], update: Callable[..., None]) -> dict[str, Any]:
    video_id = job["video_id"]
    video = _video(video_id)
    # A shutdown can interrupt the job after the source was committed.
    if video.get("source_video") and (config.LIBRARY_DIR / video_id / video["source_video"]).is_file():
        update(100, "下载完成", "已保留下载完成的原始素材。")
        return {}
    settings = get_settings(include_secret=True)
    db.execute(
        "UPDATE videos SET status='downloading', error=NULL, updated_at=? WHERE video_id=?",
        (now_iso(), video_id),
    )
    update(1, "准备下载", "正在解析视频信息与可用格式…")

    def cb(pct: float, stage: str, message: str) -> None:
        update(pct, stage, message)

    try:
        outcome = await download_video(video_id, settings, progress_cb=cb)
    except DownloadError:
        raise
    except Exception as exc:
        raise DownloadError(f"下载过程发生异常：{exc}") from exc

    audio_check = None
    if settings.get("extract", {}).get("audio_check") and outcome.get("source_subtitle"):
        update(99, "本地抽检", "对照原片语音与下载字幕…")
        try:
            audio_check = await quality.check(_video(video_id), settings)
        except Exception:
            outcome["warning"] = " ".join(filter(None, [outcome.get("warning"), "音轨抽检失败，可在字幕页重试。"]))
    update_manifest(
        video_id,
        audio_check=audio_check,
        source_video=outcome.get("source_video"),
        source_subtitle=outcome.get("source_subtitle"),
        source_lang=outcome.get("source_lang"),
        source_kind=outcome.get("source_kind"),
        manual_subtitles=outcome.get("manual_subtitles"),
        auto_subtitles=outcome.get("auto_subtitles"),
        download_warning=outcome.get("warning"),
    )
    note = outcome.get("warning")
    if note:
        update(100, "下载完成", note)
    else:
        update(100, "下载完成", "最高画质与音质、字幕、封面和简介已整理完成。")
    return {
        "outcome": {k: v for k, v in outcome.items() if k != "raw_tail"},
        "detail_patch": {
            "warning": outcome.get("warning"),
            "source_lang": outcome.get("source_lang"),
            "source_kind": outcome.get("source_kind"),
            "manual_subtitles": len(outcome.get("manual_subtitles") or []),
            "auto_subtitles": len(outcome.get("auto_subtitles") or []),
            "parallel_fallback": outcome.get("parallel_error"),
        },
    }


async def execute_translate(job: dict[str, Any], update: Callable[..., None]) -> dict[str, Any]:
    video_id = job["video_id"]
    video = _video(video_id)
    settings = get_settings(include_secret=True)
    if not is_llm_configured(settings):
        raise PipelineError("尚未配置翻译模型：请到「设置 → 翻译模型」填写 Base URL、模型名称与 API Key。")
    source_rel = video.get("source_subtitle")
    lib = config.LIBRARY_DIR / video_id
    if not source_rel or not (lib / source_rel).exists():
        raise PipelineError("没有可用的源字幕，无法翻译。请先确认视频已下载，或在配置 Cookies 后重新下载以获取字幕。")
    source_path = lib / source_rel
    source_cues = parse_subtitle_file(source_path, auto=(video.get("source_subtitle_kind") == "auto"))
    if not source_cues:
        raise PipelineError("源字幕为空或格式无法解析。")

    db.execute(
        "UPDATE videos SET status='translating', error=NULL, updated_at=? WHERE video_id=?",
        (now_iso(), video_id),
    )
    update(2, "翻译准备", "读取全片字幕，建立内容语境…")
    client = LLMClient.from_settings(settings)
    hints, kb_entries = knowledge.build_translation_context(video, source_cues, settings)
    if kb_entries:
        update(3, "翻译准备", f"命中知识库标准译名 {len(kb_entries)} 条，将用于统一专有名词…")

    def cb(pct: float, msg: str) -> None:
        mapped = 4 + max(0.0, min(100.0, pct)) * 0.84
        update(mapped, "翻译字幕", msg)

    try:
        result = await translate_subtitles(
            client, video, _topic_brief(video), source_cues, settings["subtitle"], progress_cb=cb,
            hints=hints, kb_entries=kb_entries,
        )
    except LLMError:
        raise
    except Exception as exc:
        raise PipelineError(f"翻译失败：{exc}") from exc

    update(90, "写入字幕", "生成简体中文字幕 SRT / ASS / VTT…")
    width, height = _probe_dims(video)
    out_w, out_h = _output_dims(width, height, (settings.get("pipeline") or {}).get("burn_quality", "original"))
    _, font_name = config.resolve_font(settings)
    sub_cfg = settings["subtitle"]
    # Keep each cue's start time (text must never appear before the video shows it),
    # only extend how long it stays, then drop the punctuation that adds noise.
    # Independent picture and speech cues can start together. Never truncate one to the other.
    final_cues = list(result.cues) if video.get("source_subtitle_kind") == "fusion" else extend_cue_durations(
        list(result.cues),
        min_dur_ms=int(float(sub_cfg.get("min_duration", 1.2)) * 1000),
    )
    final_cues = [Cue(c.index, c.start_ms, c.end_ms, minimize_punctuation(c.text)) for c in final_cues]
    positions = _cue_positions(lib, source_rel)
    srt, ass = render_srt_and_ass(
        final_cues, sub_cfg, font_name, out_w, out_h, layout=_burn_layout(video, settings), positions=positions
    )
    vtt = cues_to_vtt(final_cues)
    tdir = lib / "translation"
    tdir.mkdir(parents=True, exist_ok=True)
    with versions.change(video, "重新翻译前"):
        atomic_write_text(tdir / "zh-Hans.srt", srt)
        atomic_write_text(tdir / "zh-Hans.ass", ass)
        atomic_write_text(tdir / "zh-Hans.vtt", vtt)
        meta = {
            "model": result.model,
            "translated_at": now_iso(),
            "chunk_count": result.chunk_count,
            "source": {
                "file": source_rel,
                "language": video.get("source_lang"),
                "kind": video.get("source_subtitle_kind"),
                "cues": len(source_cues),
            },
            "analysis": result.analysis,
            "hints": hints,
            "kb": {
                "entries": len(kb_entries),
                "names": [f"{e['source']} → {e['target']}" for e in kb_entries[:24]],
                "kbs": sorted({e.get("kb_name") or "" for e in kb_entries if e.get("kb_name")}),
            },
            "raw_translations": result.raw_translations,
        }
        atomic_write_text(tdir / "translation_meta.json", json.dumps(meta, ensure_ascii=False, indent=2))

        patch = versions.invalidate(video)
        db.execute(
            """UPDATE videos SET translated_srt='translation/zh-Hans.srt', translated_ass='translation/zh-Hans.ass',
               review_json=NULL, embedded_video=NULL, status='translated', error=NULL, updated_at=? WHERE video_id=?""",
            (now_iso(), video_id),
        )
        update_manifest(
            video_id,
            **patch,
            translated_at=meta["translated_at"],
            translation_model=result.model,
            translation_cues=len(final_cues),
        )
    update(100, "翻译完成", f"已生成 {len(final_cues)} 条简体中文字幕。")
    return {
        "detail_patch": {
            "model": result.model,
            "cues": len(final_cues),
            "chunks": result.chunk_count,
            "analysis_summary": result.analysis.get("summary", "")[:400],
            "kb_entries": len(kb_entries),
        }
    }


def _cue_positions(lib: Path, source_rel: str | None) -> dict[int, dict[str, float]]:
    """Per-cue on-screen positions recorded by picture OCR (effect / overlay subtitles)."""
    if not source_rel:
        return {}
    meta_path = (lib / source_rel).parent / "extract_meta.json"
    if not meta_path.exists():
        return {}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[int, dict[str, float]] = {}
    for item in meta.get("cue_positions") or []:
        try:
            out[int(item["index"])] = {
                "top": float(item.get("top", 0.0)),
                "bottom": float(item.get("bottom", 0.0)),
                "cx": float(item.get("cx", 0.5)),
            }
        except Exception:
            continue
    return out


def _load_analysis(video_id: str, lib: Path) -> dict[str, Any] | None:
    p = lib / "translation" / "translation_meta.json"
    if not p.exists():
        return None
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
        analysis = meta.get("analysis")
        if isinstance(analysis, dict) and analysis.get("summary"):
            return analysis
    except Exception:
        pass
    return None


async def execute_review(job: dict[str, Any], update: Callable[..., None]) -> dict[str, Any]:
    video_id = job["video_id"]
    video = _video(video_id)
    settings = get_settings(include_secret=True)
    if not is_llm_configured(settings):
        raise PipelineError("尚未配置翻译模型：请到「设置 → 翻译模型」完成配置后再审校。")
    lib = config.LIBRARY_DIR / video_id
    source_rel = video.get("source_subtitle")
    zh_srt_rel = video.get("translated_srt") or "translation/zh-Hans.srt"
    if not source_rel or not (lib / source_rel).exists():
        raise PipelineError("缺少源字幕，无法审校。")
    if not (lib / zh_srt_rel).exists():
        raise PipelineError("缺少简体中文译文，请先完成翻译。")
    source_kind = video.get("source_subtitle_kind") or ""
    source_cues = parse_subtitle_file(lib / source_rel, auto=(source_kind == "auto"))
    zh_cues = parse_subtitle_file(lib / zh_srt_rel, auto=False)
    if not source_cues or not zh_cues:
        raise PipelineError("字幕文件为空或无法解析。")
    if source_kind == "auto":
        # Auto captions use rolling windows; mirror the same overlap clamp on the
        # translation so both timelines stay identical (no false timing mismatches).
        clamp_rolling_timings(zh_cues)
    if len(source_cues) != len(zh_cues):
        # Translations are merged into sentence-level cues, so rebuild the source
        # timeline to match before reviewing.
        source_cues = align_source_to_translation(source_cues, zh_cues)

    db.execute(
        "UPDATE videos SET status='reviewing', error=NULL, updated_at=? WHERE video_id=?",
        (now_iso(), video_id),
    )
    update(2, "审校准备", "载入全片内容提要与字幕…")
    client = LLMClient.from_settings(settings)
    topic_brief = _topic_brief(video)
    hints, kb_entries = knowledge.build_translation_context(video, source_cues, settings)
    analysis = _load_analysis(video_id, lib)
    if analysis is None:
        update(3, "内容分析", "补全全片内容提要…")
        analysis = await analyze_content(client, video, topic_brief, source_cues, hints=hints, kb_entries=kb_entries)

    def cb(pct: float, msg: str) -> None:
        mapped = 4 + max(0.0, min(100.0, pct)) * 0.86
        update(mapped, "审校字幕", msg)

    try:
        result = await review_subtitles(
            client, video, topic_brief, analysis, source_cues, zh_cues, settings["subtitle"],
            source_language=video.get("source_lang") or "",
            source_kind=video.get("source_subtitle_kind") or "",
            source_file=source_rel,
            progress_cb=cb,
            hints=hints,
            kb_entries=kb_entries,
        )
    except LLMError:
        raise
    except Exception as exc:
        raise PipelineError(f"审校失败：{exc}") from exc

    update(91, "写入终稿", "保存审校后的字幕、审校报告与数据…")
    width, height = _probe_dims(video)
    out_w, out_h = _output_dims(width, height, (settings.get("pipeline") or {}).get("burn_quality", "original"))
    _, font_name = config.resolve_font(settings)
    srt, ass = render_srt_and_ass(
        result.cues, settings["subtitle"], font_name, out_w, out_h,
        layout=_burn_layout(video, settings), positions=_cue_positions(lib, source_rel),
    )
    vtt = cues_to_vtt(result.cues)
    tdir = lib / "translation"
    tdir.mkdir(parents=True, exist_ok=True)
    with versions.change(video, "审校前"):
        atomic_write_text(tdir / "zh-Hans.srt", srt)
        atomic_write_text(tdir / "zh-Hans.ass", ass)
        atomic_write_text(tdir / "zh-Hans.vtt", vtt)
        atomic_write_text(tdir / "review.json", json.dumps(result.review, ensure_ascii=False, indent=2))
        atomic_write_text(tdir / "review_report.md", result.report_md)

        patch = versions.invalidate(video, review=False)
        db.execute(
            """UPDATE videos SET translated_srt='translation/zh-Hans.srt', translated_ass='translation/zh-Hans.ass',
               review_json=?, embedded_video=NULL, status='reviewed', error=NULL, updated_at=? WHERE video_id=?""",
            (json.dumps(result.review, ensure_ascii=False), now_iso(), video_id),
        )
        update_manifest(
            video_id,
            **patch,
            reviewed_at=result.review.get("reviewed_at"),
            review_model=result.review.get("model"),
            review_score=result.review.get("overall_score"),
            review_passed=result.review.get("passed"),
        )
    update(100, "审校完成", f"综合评分 {result.review['overall_score']} 分 · 修订 {result.review['stats']['issues_fixed']} 处")
    return {
        "detail_patch": {
            "overall_score": result.review["overall_score"],
            "passed": result.review["passed"],
            "scores": result.review["scores"],
            "issues_fixed": result.review["stats"]["issues_fixed"],
            "issues_open": result.review["stats"]["issues_open"],
        }
    }


async def execute_burn(job: dict[str, Any], update: Callable[..., None]) -> dict[str, Any]:
    video_id = job["video_id"]
    video = _video(video_id)
    settings = get_settings(include_secret=True)
    lib = config.LIBRARY_DIR / video_id
    if not video.get("source_video") or not (lib / video["source_video"]).exists():
        raise PipelineError("找不到原视频，无法内嵌字幕。")
    ass_rel = video.get("translated_ass") or "translation/zh-Hans.ass"
    if not (lib / ass_rel).exists():
        raise PipelineError("缺少简体中文字幕文件，请先完成翻译。")
    source_path = lib / video["source_video"]
    try:
        src_info = probe_media(source_path)
    except MediaError as exc:
        raise PipelineError(str(exc)) from exc
    if not src_info.get("width") or not src_info.get("height"):
        raise PipelineError("无法读取原视频分辨率。")

    db.execute(
        "UPDATE videos SET status='burning', error=NULL, updated_at=? WHERE video_id=?",
        (now_iso(), video_id),
    )
    update(1, "准备内嵌", "准备字体与字幕样式，开始重编码…")
    pipe = settings.get("pipeline", {})
    slug = slugify_title(video.get("title") or video_id, 44)
    out_rel = f"output/{slug}_{video_id}_zh-Hans.mp4"
    # Never overwrite a detached old film or a user file with the same name.
    if (lib / out_rel).exists() and video.get("embedded_video") != out_rel:
        out_rel = f"output/{slug}_{video_id}_{uuid.uuid4().hex[:12]}_zh-Hans.mp4"
    out_path = lib / out_rel
    out_path.parent.mkdir(parents=True, exist_ok=True)

    def cb(pct: float, msg: str) -> None:
        mapped = 2 + max(0.0, min(100.0, pct)) * 0.92
        update(mapped, "内嵌字幕", msg)

    try:
        result = await asyncio.to_thread(
            burn_subtitles,
            source_path,
            lib / ass_rel,
            out_path,
            duration=src_info.get("duration"),
            quality=pipe.get("burn_quality", "original"),
            preset=pipe.get("burn_preset", "fast"),
            crf=int(pipe.get("burn_crf", 18)),
            encoder=pipe.get("burn_encoder", "auto"),
            source_info=src_info,
            progress_cb=cb,
            layout=_burn_layout(video, settings),
            font_files=config.burn_fonts_for(settings),
        )
    except BurnSpaceError:
        raise
    except MediaError as exc:
        raise PipelineError(str(exc)) from exc
    except Exception as exc:
        raise PipelineError(f"字幕内嵌失败：{exc}") from exc

    update(97, "校验成片", "校验输出时长、分辨率与编码…")
    db.execute(
        "UPDATE videos SET embedded_video=?, status='ready', error=NULL, updated_at=? WHERE video_id=?",
        (out_rel, now_iso(), video_id),
    )
    update_manifest(video_id, embedded_stale=False, embedded_video=out_rel, burn_checks=result["checks"], burned_at=now_iso())
    update(100, "内嵌完成", "已生成内嵌简体中文字幕的成片。")
    return {"detail_patch": {"checks": result["checks"], "embedded_video": out_rel}}


async def execute_extract(job: dict[str, Any], update: Callable[..., None]) -> dict[str, Any]:
    """Recognize a source subtitle: embedded track -> burned-in OCR -> speech ASR."""
    video_id = job["video_id"]
    video = _video(video_id)
    settings = get_settings(include_secret=True)
    lib = config.LIBRARY_DIR / video_id
    if not video.get("source_video") or not (lib / video["source_video"]).exists():
        raise PipelineError("还没有下载原视频，无法识别字幕。")
    method = (job.get("detail") or {}).get("method") or "fusion"
    db.execute(
        "UPDATE videos SET status='extracting', error=NULL, updated_at=? WHERE video_id=?",
        (now_iso(), video_id),
    )

    def cb(pct: float, msg: str) -> None:
        mapped = 2 + max(0.0, min(100.0, pct)) * 0.96
        update(mapped, "识别字幕", msg)

    try:
        result = await asyncio.to_thread(extractor.extract_source, video_id, settings, method=method, progress_cb=cb)
    except extractor.ExtractError as exc:
        raise PipelineError(exc.message) from exc
    except Exception as exc:
        raise PipelineError(f"字幕识别失败：{exc}") from exc

    update_manifest(
        video_id,
        source_subtitle=result["file"],
        source_lang=result["language"],
        source_kind=result["method"],
        extraction={
            "method": result["method"],
            "language": result["language"],
            "file": result["file"],
            "cues": result["cues"],
            "attempts": result.get("attempts"),
            "band": (result.get("meta") or {}).get("band"),
            "graphics": (result.get("meta") or {}).get("graphics", []),
            "provider": (result.get("meta") or {}).get("provider"),
            "model": (result.get("meta") or {}).get("model"),
            "stats": (result.get("meta") or {}).get("stats"),
            "extracted_at": now_iso(),
        },
    )
    label = extractor.METHOD_LABELS.get(result["method"], result["method"])
    update(100, "识别完成", f"{label}完成：共 {result['cues']} 条字幕（{result['language']}）。")
    return {
        "detail_patch": {
            "method": result["method"],
            "language": result["language"],
            "cues": result["cues"],
            "attempts": result.get("attempts"),
        }
    }


async def execute_kb_build(job: dict[str, Any], update: Callable[..., None]) -> dict[str, Any]:
    """Build a knowledge base with the configured LLM (no video attached)."""
    settings = get_settings(include_secret=True)
    if not is_llm_configured(settings):
        raise PipelineError("尚未配置翻译模型：请到「设置 → 翻译模型」完成配置后再自动搭建知识库。")
    detail = job.get("detail") or {}
    kb_id = detail.get("kb_id")
    focus = str(detail.get("focus") or "")
    if not kb_id:
        raise PipelineError("缺少知识库 ID。")
    client = LLMClient.from_settings(settings)

    def cb(pct: float, msg: str) -> None:
        mapped = 2 + max(0.0, min(100.0, pct)) * 0.96
        update(mapped, "搭建知识库", msg)

    try:
        result = await knowledge.build_kb(
            client, int(kb_id), progress_cb=cb, settings=settings, focus=focus,
            langs=(settings.get("translation") or {}).get("kb_langs"),
            refresh=bool((job.get("detail") or {}).get("refresh")),
        )
    except knowledge.KnowledgeError as exc:
        raise PipelineError(exc.message) from exc
    except LLMError:
        raise
    except Exception as exc:
        raise PipelineError(f"知识库搭建失败：{exc}") from exc
    posts = result.get("community_posts") or 0
    if result.get("refresh"):
        update(100, "更新完成", f"知识库已增量更新：新增 {result.get('added', 0)} 条，现有共 {result['entries']} 条标准译名。")
    else:
        extra = f"（含梗与圈内用语，参考 {posts} 条社区讨论）" if posts else "（含梗与圈内用语）"
        update(100, "搭建完成", f"知识库已生成 {result['entries']} 条标准译名{extra}。")
    return {
        "detail_patch": {
            "kb_id": kb_id,
            "entries": result["entries"],
            "added": result.get("added"),
            "added_entries": result.get("added_entries") or [],
            "categories": result["categories"],
            "langs": result.get("langs") or [],
            "community_posts": posts,
            "refresh": bool(result.get("refresh")),
        }
    }
