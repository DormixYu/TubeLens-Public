"""Bundle export (zip) and file listing for the video library."""
from __future__ import annotations

import json
import uuid
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import config, db
from .utils import atomic_write_text, format_duration, fmt_upload_date, human_size, json_dumps, json_loads, now_iso, slugify_title


class ExportError(Exception):
    pass


_SOURCE_KIND_LABELS = {
    "manual": "上传者字幕",
    "auto": "YouTube 自动字幕",
    "embedded": "内嵌软字幕轨",
    "ocr": "画面硬字幕 OCR 识别",
    "asr": "语音识别 ASR",
    "fusion": "画面 OCR + 语音识别融合",
}


def update_manifest(video_id: str, **patch: Any) -> dict[str, Any]:
    row = db.query_one("SELECT manifest_json FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        return {}
    manifest = json_loads(row["manifest_json"], {}) or {}
    manifest.update(patch)
    manifest["updated_at"] = now_iso()
    db.execute(
        "UPDATE videos SET manifest_json=?, updated_at=? WHERE video_id=?",
        (json_dumps(manifest), now_iso(), video_id),
    )
    try:
        atomic_write_text(config.LIBRARY_DIR / video_id / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    except Exception:
        pass
    return manifest


def _media_url(video_id: str, rel: str) -> str:
    return "/media/" + quote(video_id) + "/" + quote(rel, safe="/")


def _add_file(files: list[dict], video_id: str, path: Path, rel: str, group: str, kind: str, label: str | None = None) -> None:
    if not path.exists() or not path.is_file():
        return
    files.append({
        "group": group,
        "kind": kind,
        "name": path.name,
        "label": label or path.name,
        "rel": rel,
        "size": path.stat().st_size,
        "size_label": human_size(path.stat().st_size),
        "url": _media_url(video_id, rel),
    })


def list_video_files(video: dict[str, Any]) -> list[dict[str, Any]]:
    vid = video["video_id"]
    lib = config.LIBRARY_DIR / vid
    files: list[dict[str, Any]] = []
    if not lib.exists():
        return files
    if video.get("source_video"):
        _add_file(files, vid, lib / video["source_video"], video["source_video"], "原视频", "video", "原画原声视频")
    if video.get("local_thumbnail"):
        _add_file(files, vid, lib / video["local_thumbnail"], video["local_thumbnail"], "封面", "image", "视频封面")
    for rel, label in (("source/video.info.json", "完整元数据 (info.json)"), ("source/video.description", "视频简介")):
        _add_file(files, vid, lib / rel, rel, "元数据", "meta", label)
    for rel in video.get("subtitle_files") or []:
        _add_file(files, vid, lib / rel, rel, "上传者字幕", "subtitle", f"上传者字幕 · {Path(rel).stem.replace('video.', '')}")
    auto_dir = lib / "source" / "subtitles" / "auto"
    if auto_dir.exists():
        for p in sorted(auto_dir.iterdir()):
            if p.suffix.lower() in (".srt", ".vtt"):
                rel = str(p.relative_to(lib)).replace("\\", "/")
                _add_file(files, vid, p, rel, "自动字幕（后备）", "subtitle", f"自动字幕 · {p.stem.replace('video.', '')}")
    for sub, label in (("embedded", "内嵌软字幕"), ("ocr", "画面字幕 OCR"), ("asr", "语音识别 ASR"), ("fusion", "OCR + 语音融合")):
        d = lib / "source" / "subtitles" / sub
        if sub != video.get("source_subtitle_kind") or not d.exists():
            continue
        for p in sorted(d.iterdir()):
            if p.name != "extract_meta.json" and p != lib / (video.get("source_subtitle") or ""):
                continue
            rel = str(p.relative_to(lib)).replace("\\", "/")
            if p.suffix.lower() in (".srt", ".vtt"):
                _add_file(files, vid, p, rel, "识别字幕", "subtitle", f"{label} · {p.name}")
            elif p.name == "extract_meta.json":
                _add_file(files, vid, p, rel, "识别字幕", "meta", f"{label} · 识别信息")
    for rel, kind, label in (
        (video.get("translated_srt") or "translation/zh-Hans.srt", "subtitle", "简体中文字幕 · SRT"),
        (video.get("translated_ass") or "translation/zh-Hans.ass", "subtitle", "简体中文字幕 · ASS"),
        ("translation/zh-Hans.vtt", "subtitle", "简体中文字幕 · VTT"),
        ("translation/review_report.md", "report", "字幕审校报告 · Markdown"),
        ("translation/review.json", "report", "字幕审校数据 · JSON"),
        ("translation/translation_meta.json", "meta", "翻译过程元数据"),
    ):
        _add_file(files, vid, lib / rel, rel, "中文译文与审校", kind, label)
    if video.get("embedded_video"):
        _add_file(files, vid, lib / video["embedded_video"], video["embedded_video"], "内嵌成片", "video", "内嵌中文字幕成片")
    return files


def _read_review(video: dict[str, Any]) -> dict[str, Any] | None:
    raw = video.get("review_json")
    if raw:
        try:
            return json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            pass
    p = config.LIBRARY_DIR / video["video_id"] / "translation" / "review.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return None


def _build_readme(video: dict[str, Any], include_embedded: bool, review: dict[str, Any] | None) -> str:
    vid = video["video_id"]
    title = video.get("title") or vid
    kind = "成片包" if include_embedded else "素材包"
    lines = [
        f"# {title}",
        "",
        f"> TubeLens 译制工作台 · {kind}",
        "",
        "## 视频信息",
        "",
        f"- 标题：{title}",
        f"- 频道：{video.get('channel') or '未知'}",
        f"- 链接：{video.get('url') or ''}",
        f"- 时长：{format_duration(video.get('duration'))}",
        f"- 发布日期：{fmt_upload_date(video.get('upload_date')) or '未知'}",
        f"- 所属主题：{video.get('topic_name') or '—'}",
        f"- 源字幕：{video.get('source_lang') or '无'}（{_SOURCE_KIND_LABELS.get(video.get('source_subtitle_kind') or '', '无')}）",
        "",
        "## 包内文件",
        "",
    ]
    if include_embedded:
        lines += [
            "- `video/`：内嵌简体中文字幕的成片（H.264 重编码，字幕已烧录进画面）",
            "- `video/thumbnail.jpg`：视频封面",
        ]
    else:
        lines += [
            "- `video/`：YouTube 最高画质 + 最高音质合并的原视频（未内嵌字幕）",
            "- `subtitles/original/`：YouTuber 自己上传的全部字幕（SRT）",
            "- `subtitles/auto/`：当没有上传者字幕时，作为翻译后备下载的自动字幕",
            "- `subtitles/zh-Hans/`：当前简体中文字幕（SRT / ASS，ASS 使用苹方 PingFang SC 字体）",
            "- `subtitles/recognized/`：当 YouTube 没有字幕时，由内嵌软字幕 / 画面 OCR / 语音识别得到的源字幕与识别信息",
            "- `metadata/`：完整 info.json 元数据与视频简介",
            "- `review/`：字幕审校报告与数据",
            "- `video/thumbnail.jpg`：视频封面",
        ]
    lines.append("")
    if (video.get("manifest") or {}).get("review_stale"):
        lines.append("字幕已变更，旧审校报告已过期，未随包导出。")
    if review:
        scores = review.get("scores") or {}
        lines += [
            "## 译制与审校",
            "",
            f"- 综合评分：**{review.get('overall_score', '—')} / 100**（{'通过' if review.get('passed') else '建议人工复核'}）",
            f"- 时间轴 {scores.get('timeline', '—')} · 准确性 {scores.get('accuracy', '—')} · 易读性 {scores.get('readability', '—')} · 中文表达 {scores.get('chinese', '—')}",
            f"- 审校模型：{review.get('model', '—')}",
            f"- 结论：{review.get('summary', '')}",
            "",
        ]
        brief = review.get("content_brief") or {}
        if brief.get("summary"):
            lines += ["### 全片内容提要", "", brief["summary"], ""]
    elif video.get("translated_srt"):
        lines += ["## 译制说明", "", "本包包含简体中文译文，尚未完成自动审校。", ""]
    else:
        lines += ["## 译制说明", "", "本包仅包含下载的原始素材，尚未生成简体中文译文。", ""]
    lines += [
        "## 使用说明",
        "",
        "- `zh-Hans.srt` 可配合任意播放器外挂加载；`zh-Hans.ass` 保留了字体（苹方 PingFang SC）、字号与描边样式，适合在支持 ASS 的播放器或剪辑软件中使用。",
        "- 原始素材版权归原作者所有，请遵守 YouTube 服务条款与当地法律，仅用于个人学习、研究与无障碍观看，不要二次分发。",
        "- 审校报告由程序校验与语言模型共同生成，专有名词、文化语境与时间轴异常仍建议结合原片人工复核。",
        "",
        f"导出时间：{now_iso()}",
        "",
    ]
    return "\n".join(lines)


def export_bundle(video_id: str, include_embedded: bool = False) -> tuple[Path, str]:
    row = db.query_one("SELECT * FROM videos WHERE video_id = ?", (video_id,))
    if not row:
        raise ExportError("视频不存在。")
    video = db.video_to_dict(row)
    lib = config.LIBRARY_DIR / video_id
    if not video.get("source_video") or not (lib / video["source_video"]).exists():
        raise ExportError("素材尚未下载完成，暂时无法打包。")
    if include_embedded:
        if video["manifest"].get("embedded_stale"):
            raise ExportError("字幕已变更，请重新生成内嵌成片后再导出。")
        emb = video.get("embedded_video")
        if not emb or not (lib / emb).exists():
            raise ExportError("还没有生成内嵌字幕成片，请先生成内嵌视频。")

    config.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    kind = "film" if include_embedded else "source"
    zip_name = f"{video_id}_{kind}_bundle.zip"
    zip_path = config.EXPORTS_DIR / zip_name
    tmp_path = config.EXPORTS_DIR / f".{video_id}_{kind}_{uuid.uuid4().hex}.tmp.zip"
    root = f"{slugify_title(video.get('title') or video_id)}_{video_id}"
    review = _read_review(video)
    readme = _build_readme(video, include_embedded, review)

    entries: list[tuple[Path, str, bool]] = []  # (path, arcname, compress)

    def add(path: Path | None, arc: str, compress: bool = True) -> None:
        if path and path.exists() and path.is_file():
            entries.append((path, f"{root}/{arc}", compress))

    if include_embedded:
        emb = lib / video["embedded_video"]
        add(emb, f"video/{emb.name}", False)
    else:
        src = lib / video["source_video"]
        add(src, f"video/{src.name}", False)
        for rel in video.get("subtitle_files") or []:
            p = lib / rel
            add(p, f"subtitles/original/{p.name}")
        auto_dir = lib / "source" / "subtitles" / "auto"
        if auto_dir.exists():
            for p in sorted(auto_dir.iterdir()):
                if p.suffix.lower() in (".srt", ".vtt"):
                    add(p, f"subtitles/auto/{p.name}")
        for sub in ("embedded", "ocr", "asr", "fusion"):
            rec_dir = lib / "source" / "subtitles" / sub
            if sub == video.get("source_subtitle_kind") and rec_dir.exists():
                for p in sorted(rec_dir.iterdir()):
                    if p == lib / (video.get("source_subtitle") or "") or p.name == "extract_meta.json":
                        add(p, f"subtitles/recognized/{p.name}")
    if video.get("local_thumbnail"):
        p = lib / video["local_thumbnail"]
        add(p, "video/thumbnail.jpg", False)
    if not include_embedded:
        # Product contract: a finished-film bundle contains only the burned-in
        # video and its cover. Documents and subtitles belong to source bundles.
        add(lib / "source" / "video.info.json", "metadata/info.json")
        add(lib / "source" / "video.description", "metadata/description.txt")
        for name in ("zh-Hans.srt", "zh-Hans.ass", "zh-Hans.vtt"):
            add(lib / "translation" / name, f"subtitles/zh-Hans/{name}")
        add(lib / "translation" / "review_report.md", "review/review_report.md")
        add(lib / "translation" / "review.json", "review/review.json")

    try:
        with zipfile.ZipFile(tmp_path, "w", allowZip64=True) as zf:
            if not include_embedded:
                zf.writestr(f"{root}/README.md", readme, compress_type=zipfile.ZIP_DEFLATED)
            for path, arc, compress in entries:
                method = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
                zf.write(path, arc, compress_type=method)
        tmp_path.replace(zip_path)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass
    return zip_path, zip_name
