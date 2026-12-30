"""Persistent application settings stored in SQLite."""
from __future__ import annotations

import copy
from threading import Lock
from typing import Any
from urllib.parse import urlparse

from . import db
from .utils import json_dumps, json_loads

DEFAULT_SETTINGS: dict[str, Any] = {
    "llm": {
        "preset": "deepseek",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "temperature": 0.2,
        "timeout": 180,
        "context_analysis": True,
    },
    "pipeline": {
        "auto_translate": True,
        "auto_review": True,
        "auto_burn": False,
        "burn_quality": "original",  # original | 1080p | 720p
        "burn_preset": "fast",  # veryfast | fast | medium
        "burn_crf": 18,
        # auto：优先 Apple VideoToolbox 硬件编解码（快 3–4 倍），不可用时自动回退 libx264
        "burn_encoder": "auto",  # auto | x264 | videotoolbox
        # 各类任务并行执行的路数：下载（网络）、翻译/审校/知识库（等待 LLM）、内嵌压制（CPU）、字幕识别（CPU）
        "concurrency": {"download": 2, "llm": 2, "burn": 1, "extract": 1},
    },
    "download": {
        "cookies_mode": "none",  # none | browser | file
        "cookies_browser": "chrome",
        "cookies_file": "",
        "proxy": "",
        "download_auto_captions": True,
        "max_manual_sub_langs": 12,
        "preferred_source_lang": "auto",
        "retries": 3,
        "concurrent_fragments": 8,
        "http_chunk_size_mb": 4,
    },
    "subtitle": {
        "max_chars_per_line": 26,
        "max_lines": 2,
        "max_cps": 7.0,
        "min_duration": 1.2,
        "font_size": 60,
        "font_family": "",  # 留空 = 自动（系统苹方 PingFang SC）
        "font_file": "",  # 自定义字体文件（.ttf / .otf / .ttc），优先于 font_family
    },
    "discovery": {
        "scheduler_enabled": True,
        "enrich_top_n": 8,
    },
    "translation": {
        "keywords": [],  # 用户提前输入的关键词：让译文向这些方向/领域靠拢
        "kb_enabled": True,  # 翻译时自动注入命中的知识库标准译名
        "kb_max_entries": 40,
        # 知识库搭建时同步收录这些语言的原文字幕写法（如 en/ko/ja），命中后统一译成简体中文
        "kb_langs": ["en", "ko", "ja"],
        # 定期增量更新知识库（只补充新条目，不覆盖手动修改）
        "kb_auto_update": True,
        "kb_update_days": 30,
    },
    "extract": {
        "audio_check": False,
        "auto_extract": True,  # 下载后没有字幕时自动识别（内嵌软字幕 → 画面字幕 OCR → 语音识别）
        "use_embedded": True,
        "use_ocr": True,
        "use_asr": True,
        "prefer": "ocr_first",  # ocr_first | asr_first | fusion
        "ocr_interval": 0.3,
        "ocr_min_confidence": 0.4,
        "ocr_region": "bottom",  # bottom | lower_half | full
        "ocr_langs": "auto",  # auto | ko,en | en | ko | zh
        "ocr_placement": "above",  # above（中文在原字幕上方，双语）| cover（覆盖原字幕）
        "asr_provider": "auto",  # auto | local | api
        "asr_model": "small",
        "asr_language": "auto",
        "asr_api_base_url": "",
        "asr_api_key": "",
        "asr_api_model": "whisper-1",
    },
}

_BROWSERS = {"chrome", "safari", "firefox", "edge", "brave", "chromium", "opera", "vivaldi", "whale"}
_BURN_PRESETS = {"veryfast", "fast", "medium", "slow"}
_BURN_QUALITIES = {"original", "1080p", "720p"}
_BURN_ENCODERS = {"auto", "x264", "videotoolbox"}
_COOKIE_MODES = {"none", "browser", "file"}
_OCR_PLACEMENTS = {"above", "cover"}
_OCR_REGIONS = {"bottom", "lower_half", "full"}
_EXTRACT_PREFER = {"ocr_first", "asr_first", "fusion"}
_ASR_PROVIDERS = {"auto", "local", "api"}
_ASR_MODELS = {"tiny", "base", "small", "medium", "large-v3", "large-v3-turbo"}
_OCR_LANG_MODES = {"auto", "ko,en", "en", "ko", "zh"}
_ASR_LANGS = {"auto", "ko", "en", "ja", "zh"}
_KB_LANGS = {"en", "ko", "ja", "zh", "es", "fr", "de", "pt", "ru", "th", "vi", "id", "it"}


def _clamp(value: Any, lo: float, hi: float, cast=float):
    try:
        v = cast(value)
    except Exception:
        return None
    return max(lo, min(hi, v))


def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        elif k in out:
            out[k] = v
    return out


def _sanitize(settings: dict[str, Any]) -> dict[str, Any]:
    s = copy.deepcopy(settings)
    llm = s["llm"]
    llm["preset"] = str(llm.get("preset") or "custom").strip()[:40]
    llm["base_url"] = str(llm.get("base_url") or "").strip().rstrip("/")
    llm["api_key"] = str(llm.get("api_key") or "").strip()
    llm["model"] = str(llm.get("model") or "").strip()
    llm["temperature"] = _clamp(llm.get("temperature", 0.2), 0.0, 1.2, float) or 0.0
    llm["timeout"] = _clamp(llm.get("timeout", 180), 20, 900, int) or 180
    llm["context_analysis"] = bool(llm.get("context_analysis", True))

    p = s["pipeline"]
    p["auto_translate"] = bool(p.get("auto_translate", True))
    p["auto_review"] = bool(p.get("auto_review", True))
    p["auto_burn"] = bool(p.get("auto_burn", False))
    p["burn_quality"] = p.get("burn_quality") if p.get("burn_quality") in _BURN_QUALITIES else "original"
    p["burn_preset"] = p.get("burn_preset") if p.get("burn_preset") in _BURN_PRESETS else "fast"
    p["burn_crf"] = _clamp(p.get("burn_crf", 18), 14, 28, int) or 18
    p["burn_encoder"] = p.get("burn_encoder") if p.get("burn_encoder") in _BURN_ENCODERS else "auto"
    conc_raw = p.get("concurrency") if isinstance(p.get("concurrency"), dict) else {}
    conc: dict[str, int] = {}
    for lane, dflt in (("download", 2), ("llm", 2), ("burn", 1), ("extract", 1)):
        conc[lane] = _clamp(conc_raw.get(lane, dflt), 1, 6, int) or dflt
    p["concurrency"] = conc

    d = s["download"]
    d["cookies_mode"] = d.get("cookies_mode") if d.get("cookies_mode") in _COOKIE_MODES else "none"
    d["cookies_browser"] = d.get("cookies_browser") if d.get("cookies_browser") in _BROWSERS else "chrome"
    d["cookies_file"] = str(d.get("cookies_file") or "").strip()
    d["proxy"] = str(d.get("proxy") or "").strip()
    d["download_auto_captions"] = bool(d.get("download_auto_captions", True))
    d["max_manual_sub_langs"] = _clamp(d.get("max_manual_sub_langs", 12), 1, 40, int) or 12
    d["preferred_source_lang"] = str(d.get("preferred_source_lang") or "auto").strip()[:20]
    d["retries"] = _clamp(d.get("retries", 3), 0, 10, int) or 0
    d["concurrent_fragments"] = _clamp(d.get("concurrent_fragments", 8), 1, 32, int) or 1
    d["http_chunk_size_mb"] = _clamp(d.get("http_chunk_size_mb", 4), 0, 64, int) or 0

    sub = s["subtitle"]
    sub["max_chars_per_line"] = _clamp(sub.get("max_chars_per_line", 26), 10, 40, int) or 26
    sub["max_lines"] = _clamp(sub.get("max_lines", 2), 1, 3, int) or 2
    sub["max_cps"] = _clamp(sub.get("max_cps", 7.0), 3.0, 20.0, float) or 7.0
    sub["min_duration"] = _clamp(sub.get("min_duration", 1.2), 0.3, 5.0, float) or 1.2
    sub["font_size"] = _clamp(sub.get("font_size", 60), 28, 120, int) or 60
    sub["font_family"] = str(sub.get("font_family") or "").strip()[:80]
    sub["font_file"] = str(sub.get("font_file") or "").strip()[:400]

    disc = s["discovery"]
    disc["scheduler_enabled"] = bool(disc.get("scheduler_enabled", True))
    disc["enrich_top_n"] = _clamp(disc.get("enrich_top_n", 8), 0, 20, int) or 0

    tr = s["translation"]
    kws_raw = tr.get("keywords") if isinstance(tr.get("keywords"), list) else []
    kws: list[str] = []
    for item in kws_raw:
        k = str(item).strip()[:60]
        if k and k not in kws:
            kws.append(k)
    tr["keywords"] = kws[:24]
    tr["kb_enabled"] = bool(tr.get("kb_enabled", True))
    tr["kb_max_entries"] = _clamp(tr.get("kb_max_entries", 40), 0, 120, int) or 0
    langs_raw = tr.get("kb_langs") if isinstance(tr.get("kb_langs"), list) else ["en", "ko", "ja"]
    langs: list[str] = []
    for item in langs_raw:
        code = str(item).strip().lower()[:8]
        if code in _KB_LANGS and code not in langs:
            langs.append(code)
    tr["kb_langs"] = langs[:8]
    tr["kb_auto_update"] = bool(tr.get("kb_auto_update", True))
    tr["kb_update_days"] = _clamp(tr.get("kb_update_days", 30), 1, 365, int) or 30

    ex = s["extract"]
    for key in ("auto_extract", "use_embedded", "use_ocr", "use_asr"):
        ex[key] = bool(ex.get(key, True))
    ex["audio_check"] = bool(ex.get("audio_check", False))
    ex["prefer"] = ex.get("prefer") if ex.get("prefer") in _EXTRACT_PREFER else "ocr_first"
    ex["ocr_interval"] = _clamp(ex.get("ocr_interval", 0.5), 0.2, 3.0, float) or 0.5
    ex["ocr_min_confidence"] = _clamp(ex.get("ocr_min_confidence", 0.4), 0.1, 0.95, float) or 0.4
    ex["ocr_region"] = ex.get("ocr_region") if ex.get("ocr_region") in _OCR_REGIONS else "bottom"
    ex["ocr_langs"] = ex.get("ocr_langs") if ex.get("ocr_langs") in _OCR_LANG_MODES else "auto"
    ex["ocr_placement"] = ex.get("ocr_placement") if ex.get("ocr_placement") in _OCR_PLACEMENTS else "above"
    ex["asr_provider"] = ex.get("asr_provider") if ex.get("asr_provider") in _ASR_PROVIDERS else "auto"
    ex["asr_model"] = ex.get("asr_model") if ex.get("asr_model") in _ASR_MODELS else "small"
    ex["asr_language"] = ex.get("asr_language") if ex.get("asr_language") in _ASR_LANGS else "auto"
    ex["asr_api_base_url"] = str(ex.get("asr_api_base_url") or "").strip().rstrip("/")
    ex["asr_api_key"] = str(ex.get("asr_api_key") or "").strip()
    ex["asr_api_model"] = str(ex.get("asr_api_model") or "").strip()[:80] or "whisper-1"
    return s


def get_settings(include_secret: bool = False) -> dict[str, Any]:
    rows = db.query_all("SELECT key, value FROM settings")
    stored = {r["key"]: json_loads(r["value"], {}) for r in rows}
    merged = _deep_merge(DEFAULT_SETTINGS, stored)
    merged = _sanitize(merged)
    if include_secret:
        return merged
    out = copy.deepcopy(merged)
    key = out["llm"].pop("api_key", "")
    out["llm"]["api_key_set"] = bool(key)
    out["llm"]["configured"] = is_llm_configured(merged)
    asr_key = out["extract"].pop("asr_api_key", "")
    out["extract"]["asr_api_key_set"] = bool(asr_key)
    return out


def is_llm_configured(settings: dict[str, Any] | None = None) -> bool:
    s = settings or get_settings(include_secret=True)
    llm = s["llm"]
    if not llm.get("base_url") or not llm.get("model"):
        return False
    if llm.get("api_key"):
        return True
    try:
        host = (urlparse(llm["base_url"]).hostname or "").lower()
    except Exception:
        host = ""
    return host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}


def cookies_configured(settings: dict[str, Any] | None = None) -> bool:
    s = settings or get_settings(include_secret=True)
    d = s["download"]
    mode = d.get("cookies_mode")
    if mode == "browser":
        return True
    if mode == "file":
        path = d.get("cookies_file")
        if not path:
            return False
        try:
            from pathlib import Path

            p = Path(path).expanduser()
            return p.exists() and p.stat().st_size > 0
        except Exception:
            return False
    return False


_settings_lock = Lock()


def update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    # Browser import runs off the event loop and can race a form save.
    with _settings_lock:
        return _update_settings(patch)


def _update_settings(patch: dict[str, Any]) -> dict[str, Any]:
    current = get_settings(include_secret=True)
    patch = copy.deepcopy(patch or {})
    llm_patch = patch.get("llm")
    if isinstance(llm_patch, dict):
        clear = bool(llm_patch.pop("clear_api_key", False))
        if clear:
            llm_patch["api_key"] = ""
        elif not str(llm_patch.get("api_key") or "").strip():
            # Empty password field means "keep the saved key".
            llm_patch.pop("api_key", None)
        llm_patch.pop("api_key_set", None)
        llm_patch.pop("configured", None)
    ex_patch = patch.get("extract")
    if isinstance(ex_patch, dict):
        clear = bool(ex_patch.pop("clear_asr_api_key", False))
        if clear:
            ex_patch["asr_api_key"] = ""
        elif not str(ex_patch.get("asr_api_key") or "").strip():
            ex_patch.pop("asr_api_key", None)
        ex_patch.pop("asr_api_key_set", None)
    merged = _deep_merge(current, patch)
    merged = _sanitize(merged)
    for key in ("llm", "pipeline", "download", "subtitle", "discovery", "translation", "extract"):
        if key not in patch:
            continue
        db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json_dumps(merged[key])),
        )
    return get_settings(include_secret=False)


def asr_api_configured(settings: dict[str, Any] | None = None) -> bool:
    s = settings or get_settings(include_secret=True)
    ex = s["extract"]
    if not ex.get("asr_api_base_url") or not ex.get("asr_api_model"):
        return False
    if ex.get("asr_api_key"):
        return True
    try:
        host = (urlparse(ex["asr_api_base_url"]).hostname or "").lower()
    except Exception:
        host = ""
    return host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}
